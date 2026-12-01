# AQMI

AQMI is an agricultural imagery processing service for quality inspection, orthomosaic workflow handling, and farmland information extraction.

## Requirements

- Windows runtime for the Metashape workflow
- Python 3.12+
- CUDA-capable NVIDIA GPU for model inference workloads
- GDAL. On Windows this project uses the wheel under `lib/` via `uv`
- Metashape 2.x bundled Python needs extra packages installed manually
  (the pipeline runs them in-process): `numpy<2.1` (3.9-compatible),
  `pymupdf` (report page numbers), and `toml` + `dacite` (multispectral
  pipeline config, `aqmi_ms/config.py`), e.g.
  `python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple numpy<2.1 pymupdf toml dacite`.
  Reinstall them after upgrading or reinstalling Metashape.

## Install

```sh
pip install uv
uv venv
uv sync
```

Install test dependencies when needed:

```sh
uv sync --group test
```

## Configuration

Copy `config.toml` from `config.example.toml` for local development.
`config.toml` is machine-local and is NOT tracked by git (add yours and keep
it out of commits; the example file documents every key).

Sensitive values should be provided by environment variables:

- `AQMI_METASHAPE_SOFTWARE_PATH`
- `AQMI_MODEL_DRY_LAND_MODEL_PATH`
- `AQMI_CALLBACK_URL`
- `AQMI_CALLBACK_SECRET_KEY`
- `AQMI_CALLBACK_SIGNATURE`
- `AQMI_STANDALONE_ENABLED`
- `AQMI_STANDALONE_STALE_SECONDS`
- `AQMI_DELIVERY_ENABLED`
- `AQMI_DELIVERY_ENDPOINT`
- `AQMI_DELIVERY_ACCESS_KEY`
- `AQMI_DELIVERY_SECRET_KEY`
- `AQMI_DELIVERY_NATIVE_BUCKET`
- `AQMI_DELIVERY_CALLBACK`

Large runtime assets such as `.pt` model weights and `.tif` imagery should not be committed with the service code.

## Run

```sh
uv run python -m aqmi.server.app
```

Health check:

```sh
curl http://127.0.0.1:1089/health
```

## Processing APIs

- `POST /qt` for visible-light UAV data
- `POST /multispectral` for multispectral UAV data
- `POST /process` for unified dispatch

`/process` accepts `processType`:

- `visible`
- `multispectral`
- `both`
- `auto` (default, auto-detect from file names)

## Raster Postprocess

Post-Metashape raster logic lives under `aqmi/postprocess/`:

- `raster_crop.py`: aligned NoData/white-edge cropping for `rgb.tif` and `rgb_extract.tif`
- `enhance.py`: low-frequency illumination/color enhancement for `rgb.tif`
- `workflow.py`: joint-output postprocess orchestration

Visible-light output naming: `rgb.tif` raw orthomosaic → `rgb_cropped.tif`
cropped → `rgb_enhanced.tif` cropped + dodging/color balancing (color balancing
stays neutral unless a reference image is provided).

Batch pipeline entry points (Metashape child output is filtered — per-camera
processing lines go to a full log file only; pass `--verbose` to echo everything):

```sh
uv run python tests/run_joint_postprocess.py --input F:/Project/photos --output output/demo_rgb.tif
uv run python tests/run_multispectral_full.py --input F:/Project/photos --output output/demo_ms.tif
uv run python tests/run_multispectral_resume.py --project output/multispectral_project.psx --output output/demo_ms.tif
uv run python tests/run_both_pipelines.py --input F:/Project/photos --output-dir output
```

Standalone raster utilities:

```sh
uv run python tests/run_postprocess.py --rgb output/demo_rgb.tif
uv run python tests/run_enhance.py output/demo_rgb.tif
```

## Test

```sh
uv run pytest
```
