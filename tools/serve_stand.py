"""Keep the release services running and publish a stable HTTPS entry point.

The configuration lives on the deployment host. Only the generated redirect
document is uploaded to the designated public object-storage bucket.
"""
import argparse
import ctypes
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools.prepare_materials import prepare as prepare_materials

LOG = logging.getLogger("stand")
PUBLIC = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com(?=\s|[|\"/]|$)")


def healthy(url):
    try:
        with urllib.request.urlopen(url, timeout=4) as response:
            return response.status == 200
    except OSError:
        return False


def publish(config, state, url):
    if not PUBLIC.fullmatch(url):
        raise ValueError("Некорректный публичный адрес")
    alias = state / "stand.html"
    alias.write_text(
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta http-equiv="refresh" content="0;url={url}">'
        '<title>Цифровой механик</title></head><body>'
        f'<a href="{url}">Открыть рабочее место механика</a></body></html>', encoding="utf-8")
    subprocess.run([config["yc"], "storage", "s3", "cp", str(alias), config["stand_object"],
                    "--content-type", "text/html; charset=utf-8", "--cache-control", "no-store"],
                   check=True, timeout=50, env=dict(os.environ, YC_CLI_INITIALIZATION_SILENCE="true"))
    LOG.info("Опубликован проверенный адрес %s", url)


def serve(config):
    state = Path(config["state_dir"]).resolve()
    state.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=state / "stand.log", encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    cutoff = datetime.fromisoformat(config["until"]).timestamp()
    materials = Path(config["materials_dir"]).resolve()
    prepare_materials(materials)
    mock = materials / "verified-mocks" / "neurodvs_hackathon_mock_2026-11-16"
    api_port, ml_port, toir_port, model_port = (str(config[key]) for key in
                                               ("web_port", "ml_port", "toir_port", "model_port"))
    local = lambda port: "http://127.0.0.1:" + port
    revision = subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()
    env = dict(os.environ, MATERIALS_DIR=str(materials), STATE_DIR=str(state / "app"), RELEASE_REVISION=revision,
               MOCK_ML_URL=local(ml_port), MOCK_TOIR_URL=local(toir_port),
               MODEL_BASE_URL=local(model_port) + "/v1", MODEL_NAME=config["model"],
               OLLAMA_HOST="127.0.0.1:"+model_port, OLLAMA_MODELS=config["ollama_models"])
    if config.get("speech_model"):
        env["MECHANIC_SPEECH_MODEL"] = str(Path(config["speech_model"]).resolve())
    children = {}
    tunnel_log = state / "tunnel.log"
    published = None
    failures = 0
    missed_health_checks = 0

    def start(name, args, cwd):
        with (state / (name + ".log")).open("ab") as log:
            children[name] = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                              stdout=log, stderr=subprocess.STDOUT,
                                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        LOG.info("Запущен %s, PID %d", name, children[name].pid)

    services = [
        ("ml", mock, "mock_ml.app:app", ml_port),
        ("toir", mock, "mock_toir.app:app", toir_port),
        ("web", ROOT, "mechanic.app:app", api_port),
    ]
    try:
        if os.name == "nt" and config.get("keep_awake", False):
            # A scoped power request expires when this process exits. The
            # display may turn off normally; system power settings are unchanged.
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
        while time.time() < cutoff:
            for name, cwd, app, port in services:
                if name in children and children[name].poll() is None:
                    continue
                if not healthy(local(port)+"/health"):
                    start(name,[sys.executable,"-m","uvicorn",app,"--host","127.0.0.1","--port",port],cwd)
            if ("model" not in children or children["model"].poll() is not None) and not healthy(local(model_port)+"/api/tags"):
                start("model",[config["ollama"],"serve"],state)
            if "tunnel" not in children or children["tunnel"].poll() is not None:
                # Each new temporary tunnel gets a new address. The judge uses
                # a stable object URL that we change only after a live HTTP check.
                tunnel_log.write_text("",encoding="utf-8")
                start("tunnel",[config["cloudflared"],"tunnel","--no-autoupdate","--protocol","http2",
                                "--url",local(api_port),"--logfile",str(tunnel_log)],state)
                published = None
                missed_health_checks = 0
            if not published:
                with tunnel_log.open(encoding="utf-8",errors="replace") as log:
                    found = PUBLIC.search(log.read(262144))
                if found and healthy(found.group()+"/health") and healthy(local(ml_port)+"/health") and healthy(local(toir_port)+"/health"):
                    try:
                        publish(config,state,found.group())
                        published = found.group()
                        failures = 0
                    except (subprocess.SubprocessError, OSError) as exc:
                        failures += 1
                        LOG.warning("Не удалось обновить адрес стенда (%d): %s", failures,type(exc).__name__)
            elif healthy(published+"/health"):
                missed_health_checks = 0
            else:
                missed_health_checks += 1
                if missed_health_checks >= 3 and healthy(local(api_port)+"/health"):
                    LOG.warning("Три внешние проверки подряд не прошли. Восстанавливается HTTPS-туннель.")
                    children["tunnel"].terminate()
                    children["tunnel"].wait(timeout=15)
            time.sleep(10 if not published else 30)
    finally:
        if os.name == "nt" and config.get("keep_awake", False):
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        for child in children.values():
            if child.poll() is None:
                child.terminate()
        LOG.info("Завершено обслуживание этой ревизии")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    serve(json.loads(parser.parse_args().config.read_text(encoding="utf-8-sig")))
