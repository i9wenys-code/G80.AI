import logging
from app.main import DATA_ROOT
from app.worker import main

if __name__ == "__main__":
    log_dir = DATA_ROOT / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[logging.FileHandler(log_dir / "worker.log", encoding="utf-8"), logging.StreamHandler()],
    )
    main()
