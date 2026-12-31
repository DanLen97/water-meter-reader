# Reproducing the original strip reader (V1 and rollover V2)

The offline scripts under [tools/model_training](../tools/model_training) train
the original full-window reader from scratch (V1), then train the rollover-
aware revision (V2) exclusively from that locally generated V1 checkpoint.
They are separate from the reader service, not part of the Docker image,
and are not required to run an installed model.

The historical V2 export was 852,044 bytes, with SHA-256
`af8c918e52da30baacab581cbf9ddce33ff08ed02e34c9469879127f5c8cb6ef`.
It has 211,666 parameters. This identifier describes the original measured
artifact, not a required hash for newly trained weights. CUDA/cuDNN algorithm
selection, AMP, library/platform differences and floating point ordering can
make the regenerated weights differ; fixed seeds and pinned inputs reproduce
the recipe, not necessarily bit-for-bit model files or performance. Evaluate
and qualify every newly exported artifact separately.

## Setup and execution

Original environment: Windows, Python 3.12.10, PyTorch 2.8.0+cu126, NumPy
2.2.6, Pillow 12.0.0, PyArrow 20.0.0, ONNX 1.19.1, ONNX Runtime 1.23.2.
Install in a separate virtual environment from the repository root:

```powershell
py -3.12 -m venv .venv-training
.\.venv-training\Scripts\python.exe -m pip install torch==2.8.0 --index-url https://download.pytorch.org/whl/cu126
.\.venv-training\Scripts\python.exe -m pip install -r tools/model_training/requirements.txt
Set-Location tools/model_training
$python = '..\..\.venv-training\Scripts\python.exe'
& $python inputs.py download
& $python inputs.py verify
& $python -m unittest -v test_training
& $python train_original_strip.py
& $python train_original_rollover_v2.py
& $python evaluate.py v1
& $python evaluate.py v2
```

For experiments without a compatible GPU, install the matching CPU PyTorch
wheel instead. Both training scripts select CUDA when available and otherwise
use CPU, but CPU training can be much slower. Original CUDA settings include
benchmark-enabled cuDNN, mixed precision, a 48% per-process GPU memory
fraction, and 4 CPU threads. The full training data are generated in memory
(about 0.92 GB of uint8 images just for the 25k V2 training windows,
not counting label tensors, overhead or heldout sets); ensure sufficient host
memory. The unit tests use tiny generated and mocked inputs only, and need
neither CUDA nor downloaded crops.

The downloader reads the fixed manifest [inputs.json](../tools/model_training/inputs.json)
and checks SHA-256 on all files and exact sizes on the four data files.
Network access occurs only in the developer-side downloader, which accepts
the pinned HTTPS Hugging Face URL and redirects only to the exact observed
delivery host `us.aws.cdn.hf.co`. If that delivery host changes, review the new
endpoint before updating the allowlist; do not broaden it to arbitrary hosts.
Redirects are capped at five, each socket operation has a 15-second timeout,
each transfer has a 180-second hard deadline, and the download command has a
300-second aggregate transfer deadline. Each response is capped at its exact
pinned size and verified before atomic placement; failures leave no partial
installed file. Existing wrong files fail verification rather
than being silently overwritten; replace them by removing the mismatched file
and rerunning download. Both trainers verify inputs before loading any
datasets. The V2 trainer also verifies the checkpoint against the receipt
created by successful V1 training. This is a local integrity check, not an
authentication mechanism or a way to validate third-party checkpoints.

Generated outputs live only under the ignored `tools/model_training/artifacts/`
directory. The V1 run writes `original-strip/strip-original.pth`,
`v1-provenance.json`, epoch history, metrics and ONNX export; the V2 run writes
`original-strip-rollover-v2/strip-original.pth`, epoch history, synthetic
examples, recipe summary, metrics (including the input V1 and output ONNX
SHA-256 and V2 checkpoint hash) and `strip-original.onnx`. Each trainer verifies its exported ONNX
outputs against PyTorch with absolute and relative tolerances of 1e-4. The
exports use ONNX opset 17, dynamic batch, float32 normalized grayscale input
`window` of shape [N, 1, 96, 384], and four outputs: `presence` [N,96],
`digit` [N,11,96], `phase` [N,101,96], `center_offset` [N,96].
These are generated model files, not auto-installed runtime models.

## Data provenance and licensing

Only generated examples and these four publicly licensed crop files are used.
The manifest pins their original dataset revisions and exact file digests.
Neither full Badger captures, other subsets of digit-meter-dataset, third-party
weights, third-party model code or predictions, nor private reference photos
are used or included in this repository.

* **Badger Model 55 Water-Meter Drum Digits**, Three (S3CUR), 2026,
  [source](https://huggingface.co/datasets/S3CUR/badger-55-watermeter),
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/),
  revision `b49bf7505cf1212de4e4e803bc39e8ce70c6d37e`: only `slots.parquet`.
* **Meter digit images**, nliaudat,
  [source](https://huggingface.co/datasets/nliaudat/digit-meter-dataset),
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/),
  revision `a5e6f6f6a490af17c73ea28740dfd396ae3451da`:
  author's own `real_integra` (1,873 rows), `real_integra_bad_predictions`
  (1,867 rows), and `GWF_watermeter` (832 rows, **holdout only**).
  The subset name is the source author's label; the recipe uses its published
  image/label100 columns, not external predictions. No other subsets are
  downloaded.

Modifications to published crops: bilinear resize to 32×48, grayscale by
minimum RGB channel, phase relabeling using published angle/mechanism for
Badger, deduplication and conflicting-label removal for nliaudat, composition
into randomized full-window mosaics, and simulated illumination, glare/blur
and related perturbations. The original training pools contained 5,545 real
crop rows: 2,885 Badger and 2,660 Integra. Raw Parquet and images are ignored
and are not redistributed.

Badger ordinary captures are grouped by capture day using SHA-256 buckets
(70%/15%/15%); 2026-05-10 ordinary captures are excluded to avoid overlap
with the platinum burst. Platinum captures from the single continuous
revolution use contiguous phase blocks, staggered by digit, with gaps.
This is same-meter phase interpolation, not a cross-meter split.
Integra uses capture dates recovered from filenames (UTC; otherwise grouped
as missing) and 75%/13%/12% bucket boundaries. Byte-identical image rows
are deduplicated in explicit GWF, Integra, Integra-bad-predictions order;
conflicting labels for the same image bytes are excluded entirely. GWF is
held out before train/validation/test assignment, including duplicates found
in the Integra subsets.

### Font assets

The exact, unmodified OFL fonts from the original synthetic generator are
vendored so the recipe need not fetch a changing font revision. Each TTF
has its original copyright and SIL Open Font License 1.1 notice alongside
it in [fonts](../tools/model_training/fonts), and the manifest includes
both font and notice SHA-256. Original upstream commit identifiers for
these locally recovered assets are not recorded; the included bytes and
hashes are the reproducibility reference. Family split:

* Train: Roboto, Roboto Mono, IBM Plex Mono, Atkinson Hyperlegible, Barlow,
  Share Tech Mono.
* Calibration: Oswald, Anton.
* Test: Oxanium, Space Grotesk.

## Training and evaluation protocol

V1 synthesizes 6,500 original wheel windows and constructs 3,500 real
crop mosaics (10,000 total, seed 882001); selected checkpoint is the
minimum validation loss across 10 epochs. The model learns center presence,
digit classification, phase classification (0–99 plus unknown 100), and
fractional center offset.

V2 starts from the V1 checkpoint and builds 15,000 cylindrical carry/rollover
windows, 4,000 original synthetic windows, and 6,000 augmented real mosaics
(25,000 total, seed 882193). The original run generated 50,716 partially
rotated wheel phases (phase remainder 2–8, excluding unknown). V2 retains
exact center presence and adds 0.25 presence supervision to neighboring
grid cells. It trains for 16 epochs, selecting the checkpoint by
`(4 * wrong + rejected) / (correct + wrong + rejected) + 0.1 * loss`
on validation only. Both use batch size 48 and AdamW; V1 learning rate
0.0015 (cosine to 0.00012), V2 0.00065 (cosine to 0.00008), weight decay
0.0001, and gradient clipping at 5.

V1 and V2 use the identical validation/test inputs: calibration 500 synthetic
+ 500 grouped validation windows (seed 882002), heldout 700 synthetic +
700 grouped test windows (seed 882003), and independent GWF 500 holdout
mosaics (seed 882004). V2 evaluates V1 and the selected V2 on these inputs;
heldout scores do not participate in checkpoint selection. V2 evaluation
matches a detector peak within one stride, requires presence >0.35 and
digit confidence >=0.8, and rejects the unknown class. These experiments
assess wheel-level recognition under synthetic/real-crop composition, not
production reading accuracy or independent generalization to arbitrary meter
types, cameras and lighting.

The independent in-service model artifact and physical qualification gates
are separate from reproducing a training run. Do not treat generated metrics
or a successful ONNX parity check as production qualification.
