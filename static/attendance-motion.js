"use strict";

const VIDEO_LOOKAHEAD = 0.8;
const MAX_TRACK_AGE = 0.85;

function frameChange(previous, current) {
  if (!previous || previous.width !== current.width || previous.height !== current.height) return 255;
  let difference = 0;
  let count = 0;
  for (let index = 7; index < current.pixels.length; index += 29) {
    difference += Math.abs(previous.pixels[index] - current.pixels[index]);
    count++;
  }
  return difference / count;
}

// Follow the central patch of a face between recognition frames.
function followFace(face, previous, current) {
  const box = face.box;
  const { width, height } = current;
  const x = Math.round((box.x + box.width / 2) * width);
  const y = Math.round((box.y + box.height / 2) * height);
  const halfWidth = Math.max(2, Math.round(box.width * width * 0.28));
  const halfHeight = Math.max(2, Math.round(box.height * height * 0.28));
  if (x - halfWidth < 0 || y - halfHeight < 0 || x + halfWidth >= width || y + halfHeight >= height) return null;

  const points = [];
  for (let j = -3; j <= 3; j++) {
    for (let i = -4; i <= 4; i++) {
      const px = x + Math.round(i * halfWidth / 4);
      const py = y + Math.round(j * halfHeight / 3);
      const offset = py * width + px;
      points.push([offset, previous.pixels[offset]]);
    }
  }
  let best = { cost: Infinity, dx: 0, dy: 0 };
  function search(minX, maxX, minY, maxY, step) {
    for (let dy = minY; dy <= maxY; dy += step) {
      for (let dx = minX; dx <= maxX; dx += step) {
        if (x + dx - halfWidth < 0 || x + dx + halfWidth >= width ||
            y + dy - halfHeight < 0 || y + dy + halfHeight >= height) continue;
        const shift = dy * width + dx;
        let difference = 0;
        for (const [offset, value] of points) difference += Math.abs(current.pixels[offset + shift] - value);
        const cost = difference / points.length + 0.45 * (Math.abs(dx) + Math.abs(dy));
        if (cost < best.cost) best = { cost, dx, dy };
      }
    }
  }
  const radius = Math.max(4, Math.min(12, 2 * Math.round(halfWidth / 3)));
  const local = Math.min(5, radius);
  search(-local, local, -local, local, 1);
  if (radius > local && best.cost > 9) {
    search(-radius, radius, -radius, radius, 2);
    search(best.dx - 1, best.dx + 1, best.dy - 1, best.dy + 1, 1);
  }
  if (best.cost > 24) return null;
  return { ...face, box: { ...box, x: box.x + best.dx / width, y: box.y + best.dy / height } };
}

function normalizeFaces(faces, width, height) {
  return faces.map(face => ({
    ...face,
    box: { x: face.box.x / width, y: face.box.y / height, width: face.box.width / width, height: face.box.height / height },
  }));
}

function interpolateFaces(previous, next, time) {
  const fraction = (time - previous.time) / (next.time - previous.time);
  return previous.faces.map(face => {
    const match = next.faces.find(candidate => {
      const sameIdentity = face.student_id && face.student_id === candidate.student_id;
      const sameUnknown = /^Unknown #\d+$/.test(face.label) && face.label === candidate.label;
      return (sameIdentity || sameUnknown) &&
        Math.abs(candidate.box.x - face.box.x) < Math.max(face.box.width, 0.05) &&
        Math.abs(candidate.box.y - face.box.y) < Math.max(face.box.height, 0.05);
    });
    if (!match) return time - previous.time < 0.18 ? face : null;
    const box = {};
    for (const field of ["x", "y", "width", "height"]) {
      box[field] = face.box[field] + fraction * (match.box[field] - face.box[field]);
    }
    return { ...face, box };
  }).filter(Boolean);
}

class AttendanceMotion {
  constructor(video, preview, onSample, onDraw, onComplete) {
    this.video = video;
    this.preview = preview;
    this.onSample = onSample;
    this.onDraw = onDraw;
    this.onComplete = onComplete;
    this.frames = [];
    this.samples = [];
    this.pool = [];
    this.gray = document.createElement("canvas");
    this.grayContext = this.gray.getContext("2d", { willReadFrequently: true });
    this.previewContext = preview?.getContext("2d", { alpha: false });
    this.scene = 0;
    this.lastSample = -Infinity;
    this.active = true;
    this.loop = this.loop.bind(this);
    this.animation = requestAnimationFrame(this.loop);
  }

  stop() {
    this.active = false;
    cancelAnimationFrame(this.animation);
    this.frames.length = 0;
    this.samples.length = 0;
    this.pool.length = 0;
  }

  readFrame(time) {
    const { video, gray, grayContext } = this;
    const width = Math.min(240, video.videoWidth);
    const height = Math.round(video.videoHeight * width / video.videoWidth);
    if (gray.width !== width || gray.height !== height) {
      gray.width = width;
      gray.height = height;
    }
    grayContext.setTransform(this.preview ? 1 : -1, 0, 0, 1, this.preview ? 0 : width, 0);
    grayContext.drawImage(video, 0, 0, width, height);
    const rgba = grayContext.getImageData(0, 0, width, height).data;
    const pixels = new Uint8Array(width * height);
    for (let i = 0, p = 0; p < pixels.length; i += 4, p++) {
      pixels[p] = (rgba[i] * 2 + rgba[i + 1] * 5 + rgba[i + 2]) >> 3;
    }
    const frame = { time, width, height, pixels };
    if (frameChange(this.latest, frame) > 35) this.scene++;
    frame.scene = this.scene;
    if (this.preview) {
      const picture = this.pool.pop() || document.createElement("canvas");
      const pictureWidth = Math.min(960, video.videoWidth);
      const pictureHeight = Math.round(video.videoHeight * pictureWidth / video.videoWidth);
      if (picture.width !== pictureWidth || picture.height !== pictureHeight) {
        picture.width = pictureWidth;
        picture.height = pictureHeight;
      }
      picture.getContext("2d", { alpha: false }).drawImage(video, 0, 0, picture.width, picture.height);
      frame.picture = picture;
    }
    return frame;
  }

  accept(frame, faces, width, height) {
    if (!this.active || !this.latest) return;
    const sample = { time: frame.time, scene: frame.scene, frame, faces: normalizeFaces(faces, width, height) };
    if (this.preview) {
      if (frame.time >= (this.presented?.time ?? 0) - 0.25) this.samples.push(sample);
      return;
    }
    if (frame.scene !== this.latest.scene || this.latest.time - frame.time > MAX_TRACK_AGE) return;
    this.liveSample = sample;
    let previous = frame;
    for (const current of this.frames) {
      if (current.time <= previous.time) continue;
      sample.faces = sample.faces.map(face => followFace(face, previous, current)).filter(Boolean);
      previous = current;
    }
    this.onDraw(sample.faces);
  }

  loop(now) {
    const { video } = this;
    if (!this.active) return;
    const time = video.currentTime;
    if (video.readyState >= 2 && !video.paused && !video.ended &&
        (!this.latest || time - this.latest.time >= 1 / 33)) {
      const previous = this.latest;
      const frame = this.readFrame(time);
      this.latest = frame;
      this.frames.push(frame);
      if (!this.preview) {
        while (this.frames[0].time < time - MAX_TRACK_AGE) this.frames.shift();
        const sample = this.liveSample;
        if (sample && previous?.scene === frame.scene && time - sample.time <= MAX_TRACK_AGE) {
          sample.faces = sample.faces.map(face => followFace(face, previous, frame)).filter(Boolean);
          this.onDraw(sample.faces);
        } else {
          this.liveSample = null;
          this.onDraw([]);
        }
      }
      if (!this.pending && time - this.lastSample >= 0.23) {
        this.lastSample = time;
        this.pending = this.onSample(this, frame).finally(() => { this.pending = null; });
      }
    }
    if (this.preview && this.latest) this.presentVideo(now);
    if (this.active) this.animation = requestAnimationFrame(this.loop);
  }

  presentVideo(now) {
    if (!this.video.ended && this.video.paused) return;
    if (this.video.ended) this.endedAt ??= now;
    const elapsedAfterEnd = this.endedAt == null ? 0 : (now - this.endedAt) / 1000;
    const targetTime = this.video.currentTime - VIDEO_LOOKAHEAD + elapsedAfterEnd;
    let frame;
    while (this.frames.length && this.frames[0].time <= targetTime) {
      if (frame) this.pool.push(frame.picture);
      frame = this.frames.shift();
    }
    if (frame) {
      const { picture } = frame;
      if (this.preview.width !== picture.width || this.preview.height !== picture.height) {
        this.preview.width = picture.width;
        this.preview.height = picture.height;
      }
      this.previewContext.drawImage(picture, 0, 0);
      this.pool.push(picture);
      frame.picture = null;
      this.presented = frame;
    }
    if (this.presented) {
      const { time, scene } = this.presented;
      while (this.samples.length > 1 && this.samples[1].time <= time) this.samples.shift();
      const [previous, next] = this.samples;
      let faces = [];
      if (previous?.scene === scene && time >= previous.time && time - previous.time < 0.38) {
        if (next?.scene === scene && next.time - previous.time < 0.55) {
          faces = interpolateFaces(previous, next, time);
          this.videoTrack = { sample: previous, frame: this.presented, faces };
        } else {
          if (this.videoTrack?.sample !== previous) {
            this.videoTrack = { sample: previous, frame: previous.frame, faces: previous.faces };
          }
          const track = this.videoTrack;
          if (track.frame !== this.presented) {
            track.faces = track.faces.map(face => followFace(face, track.frame, this.presented)).filter(Boolean);
            track.frame = this.presented;
          }
          faces = track.faces;
        }
      }
      this.onDraw(faces);
    }
    if (this.endedAt != null && !this.frames.length && !this.pending) {
      this.onComplete();
      this.stop();
    }
  }
}
