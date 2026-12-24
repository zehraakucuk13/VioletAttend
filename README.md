# Violet Attend

Violet Attend is a reusable, local-first attendance product built for the CENG471 Image Processing project. It is not tied to a school: a team, event crew, company unit, club, course section, or any other group can keep its own people gallery, saved media, and attendance history.

The application detects and aligns faces with OpenCV YuNet, creates 128-dimensional SFace embeddings, identifies registered people, confirms matches across frames, and saves timestamped attendance in SQLite. The interface is entirely in English and uses a white/neon-purple light theme.

## Product workflows

- **Group folders:** create separate reusable groups and open each folder to manage its people.
- **Guided enrollment:** capture two front photos, left, right, up, down, and an alternate angle. The camera guide turns green after each accepted photo.
- **Live:** start the webcam and confirm identities across consecutive recognition frames while the face boxes track motion between results.
- **Video:** record a video, choose a file, or reuse a saved video. A short playback buffer keeps the face boxes synchronized with the video.
- **Photo:** take a photo, choose a file, or reuse a photo saved for the selected group.
- **Media library:** uploaded and captured media is stored locally and can be reused or deleted.
- **Unknown review:** repeated unknown faces receive temporary labels such as `Unknown #1`; they are never marked present automatically.
- **Records:** review the full session roster, correct Present or Absent results, and export CSV, Excel, or PDF.

## Included demonstration group

On first start, `gallery_importer.py` creates the protected **Volleyball Team** group and imports the curated gallery in `demo_volleyball_gallery/`:

- 16 named team members
- 7 independent reference photographs per person
- 112 reference images in total
- player and coach roles

The application detects, aligns, and embeds these reference faces once, then stores the resulting local templates under `data/faces/` and in SQLite. This is an identification gallery, not a dataset used to train SFace.

`volleyball_team_demo.mp4` is the held-out demonstration video. Its frames and thumbnail are not used for registration, which keeps reference data separate from the demo input. It appears automatically in the Volleyball Team saved-video library.

## Run

Install dependencies once:

```powershell
python -m pip install -r requirements.txt
```

Then double-click `start_violet_attend.bat`, or run:

```powershell
python app.py
```

Open `http://127.0.0.1:8765` if the browser does not open automatically.

## Recommended demonstration

### Included team video

1. Open **Live attendance** and create a session for **Volleyball Team**.
2. Select **Video**, then continue to the video workspace.
3. In **Saved videos**, choose **Volleyball Team Demonstration**.
4. Let the video finish, then end the session.
5. Open **Records** to inspect timestamps, export CSV, or delete the session.

### Enroll Fatma and Zülal live

1. Open **Groups & people** and create a new group folder.
2. Choose **Add person**, enter each person's name, and choose or create a group.
3. Follow the seven camera prompts. Each photo is captured automatically once the pose is held.
4. Create a session for that group and select **Live**.
5. Stand in view together. Each person is recorded once after multi-frame confirmation.

### Video and photo alternatives

For a live-like demo without depending on the room setup, use **Record video** or **Choose video**. For one-frame group recognition, use **Take photo** or **Choose photo**. Both types are saved under the selected group for later reuse.

## Unknown-person policy

- An unknown face is never registered or marked present automatically.
- A temporary identity is offered for review only after it is observed in at least five frames.
- The system retains at most three distinct review samples for that identity.
- At session end, the operator may **Ignore**, **Match** to a person in that group, or **Enroll with camera**.
- Camera enrollment collects seven photos and requires explicit biometric consent.
- After enrollment, the operator can match the sighting to the new profile to mark them present in that session.
- Ignored and unconfirmed temporary crops are removed from local storage.

For academic evaluation, do not register a person from the test video and then count recognition of the same frames as independent test accuracy.

## Recognition pipeline

1. YuNet face detection and five-point landmark extraction.
2. Landmark-based alignment and 112 x 112 face crop.
3. SFace embedding extraction and L2 normalization.
4. Cosine similarity against the selected group's local template gallery.
5. Best-score threshold plus best-versus-second-person margin.
6. Multi-frame confirmation for live and video sources.
7. Duplicate-safe attendance with first/last seen timestamps.

Recognition safeguards are editable from **Settings**. Photo mode uses one confident frame; live and video modes use the configured confirmation count and time window.

## Evaluation suggestions

- Identification accuracy and macro F1.
- False acceptance and false rejection rates.
- Unknown-person rejection accuracy.
- Accuracy by frontal/yaw/pitch view and lighting condition.
- End-to-end attendance accuracy.
- Processing latency and effective frames per second.

Keep gallery images separate from evaluation frames. In the report, state that YuNet and SFace are pretrained OpenCV models and distinguish them from the original group management, enrollment, media, tracking, attendance, review, and evaluation workflows implemented in this project.

To compare baseline recognition with CLAHE, annotate an independent test video in a JSON file. Keys are zero-based frame numbers and values are lists of the visible registered people's exact names. For example, {"0": ["Example Person"], "35": []} labels a frame with one known person and a frame with no known people.

    python scripts/compare_preprocessing.py --video test.mp4 --labels labels.json --group "My Group"

The script uses the same local reference gallery and matching thresholds for both runs. It reports frame-level precision, recall, F1, exact-match accuracy, and processing FPS. The FPS measurement covers preprocessing and recognition after frame decoding and resizing.

The [volleyball low-light experiment](experiments/volleyball_low_light/RAPOR.md) includes 20 independently labeled frames and measured results for the original, digitally darkened, dark + gamma, and dark + CLAHE conditions. It includes the command to reproduce the comparison.

Use **Settings → Reset** to remove locally added profiles, groups and media, and clear attendance history. The confirmation explains the deletion before it runs. The included Volleyball Team roster and its video are available after reset.

## Tests

Run backend tests:

```powershell
python -m unittest discover -s tests -v
```

With the application running, validate the complete demonstration-video path:

```powershell
python scripts/smoke_test_video.py
```

The included gallery/video smoke test expects all 16 registered identities.

## Project structure

```text
app.py                         Local HTTP server and API
database.py                    SQLite schema, migrations, and queries
face_engine.py                 Detection, alignment, embeddings, and matching
services.py                    Enrollment, confirmation, and unknown tracking
gallery_importer.py            Idempotent 16-person demo gallery import
static/                        English product interface
models/                        YuNet and SFace ONNX files
demo_volleyball_gallery/       Independent reference gallery
volleyball_team_demo.mp4       Held-out recorded-video demo
data/library/                  User-saved group videos and photos
scripts/                       Integration smoke test
tests/                         Automated backend tests
```

## Privacy and limitations

- Obtain informed consent before registering real people.
- Public-figure images are included only as proxy identities for a controlled academic demonstration.
- Protect the project directory and define retention/deletion rules before real deployment.
- Provide a manual correction path for missed or incorrect attendance.
- A face match is not an infallible identity decision.
- The project does not include a dedicated anti-spoofing/liveness model; add one before adversarial or high-risk use.
