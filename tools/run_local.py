"""Start the product and both official HTTP services with the same Python interpreter."""
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
materials = Path(os.getenv("MATERIALS_DIR", ROOT / "materials")).resolve()
mock = Path(os.getenv("MOCK_DIR", materials / "verified-mocks" / "neurodvs_hackathon_mock_2026-11-16")).resolve()
if not (mock / "mock_toir/app.py").is_file():
    sys.exit("Сначала подготовьте официальные материалы по README.")
env = dict(os.environ, MATERIALS_DIR=str(materials), MOCK_DIR=str(mock))
processes = []
try:
    for app, cwd, port, bind in [
        ("mock_ml.app:app",mock,os.getenv("ML_PORT","8001"),"127.0.0.1"),
        ("mock_toir.app:app",mock,os.getenv("TOIR_PORT","8002"),"127.0.0.1"),
        ("mechanic.app:app",ROOT,os.getenv("PORT","8750"),os.getenv("BIND_HOST","127.0.0.1")),
    ]:
        if app.startswith("mock_ml"):
            env.setdefault("MOCK_ML_URL","http://127.0.0.1:"+port)
        if app.startswith("mock_toir"):
            env.setdefault("MOCK_TOIR_URL","http://127.0.0.1:"+port)
        processes.append(subprocess.Popen([sys.executable,"-m","uvicorn",app,"--port",port,"--host",bind],cwd=cwd,env=env))
    while all(p.poll() is None for p in processes):
        time.sleep(.5)
    sys.exit("Один из сервисов остановился. Проверьте журнал запуска.")
except KeyboardInterrupt:
    pass
finally:
    for process in reversed(processes):
        if process.poll() is None:
            process.terminate()
    for process in processes:
        process.wait()
