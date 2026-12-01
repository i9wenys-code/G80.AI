import logging
import os
from pathlib import Path

from app.main import app, DATA_ROOT
import uvicorn

if __name__ == "__main__":
    log_dir = DATA_ROOT / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[
            logging.FileHandler(log_dir / "backend.log", encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="info")
