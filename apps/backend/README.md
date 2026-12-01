# 80era FastAPI backend foundation

## Windows development run

```powershell
cd apps\backend
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Health check: `http://127.0.0.1:8000/api/v1/health`

Database: `%LOCALAPPDATA%\80era\database\80era.db` by default.
Set `80ERA_DATA_DIR` to override the data root.

This is a persistence/API foundation. It does not yet execute ComfyUI, TTS, video generation, FFmpeg, or a background worker. Acceptance requests are intentionally marked `blocked_no_worker`; no fake media artifacts are created.

## Character continuity API

- `GET/PUT /api/v1/continuity/characters`
- `GET/PUT /api/v1/continuity/shots`
- `POST /api/v1/media/upload` (images only, 15 MB max)
- `GET /api/v1/media/{media_id}`
- `POST /api/v1/continuity/analyze`

The current analysis endpoint performs metadata completeness and shot-to-character linkage checks only. It does not run face recognition or visual similarity inference.
