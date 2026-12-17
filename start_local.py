"""Double-click START.cmd on Windows or run python start_local.py."""

from pathlib import Path
import hashlib
import os
import subprocess
import sys
import threading
import webbrowser

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "github"
ENV = ROOT / ".venv"
PYTHON = ENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
REQUIREMENTS = SOURCE / "requirements-local.txt"


def setup():
    if sys.version_info < (3, 10):
        raise SystemExit("Python 3.10 이상이 필요합니다.")
    if not PYTHON.exists():
        print("다이어리 전용 파이썬 환경을 만드는 중입니다.", flush=True)
        subprocess.run([sys.executable, "-E", "-s", "-m", "venv", str(ENV)], check=True)
    marker = ENV / ".pds-ready"
    digest = hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()
    if not marker.exists() or marker.read_text(encoding="ascii") != digest:
        print(
            "필요한 패키지를 설치합니다. 인터넷을 연결하고 잠시 기다려 주세요.",
            flush=True,
        )
        subprocess.run(
            [
                str(PYTHON),
                "-E",
                "-s",
                "-m",
                "pip",
                "--disable-pip-version-check",
                "install",
                "-r",
                str(REQUIREMENTS),
            ],
            check=True,
        )
        marker.write_text(digest, encoding="ascii")


def serve():
    from werkzeug.serving import make_server

    sys.path.insert(0, str(SOURCE))
    data = ROOT / "data"
    data.mkdir(exist_ok=True)
    database = data / "diary.db"
    # This launcher never connects to a remote database.
    os.environ["DATABASE_URL"] = "sqlite:///" + database.as_posix()
    os.environ.pop("RENDER", None)
    os.environ.pop("PDS_REQUIRE_POSTGRES", None)
    from app import app

    app.config.update(TRUSTED_HOSTS=["localhost", "127.0.0.1"], DEBUG=False)
    try:
        server = make_server("127.0.0.1", 5000, app, threaded=True)
    except (OSError, SystemExit):
        print("5000번 포트를 사용할 수 없어 다른 포트로 연결합니다.")
        server = make_server("127.0.0.1", 0, app, threaded=True)
    address = f"http://127.0.0.1:{server.server_port}/"
    print(
        f"\nPDS Diary   {address}\n저장 위치   {database}\n"
        "사용 중에는 이 창을 열어 두세요. 종료하려면 Ctrl+C를 누르세요.\n",
        flush=True,
    )
    if "--no-browser" not in sys.argv:
        timer = threading.Timer(0.4, webbrowser.open, args=[address])
        timer.daemon = True
        timer.start()
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    try:
        if "--serve" in sys.argv:
            serve()
        else:
            setup()
            raise SystemExit(
                subprocess.call(
                    [
                        str(PYTHON),
                        "-E",
                        "-s",
                        str(Path(__file__).resolve()),
                        "--serve",
                        *sys.argv[1:],
                    ]
                )
            )
    except KeyboardInterrupt:
        pass
    except (OSError, subprocess.CalledProcessError) as error:
        print(
            f"실행 실패. 인터넷 연결, 폴더 쓰기 권한 및 Python 설치를 확인하세요.\n{error}"
        )
        raise SystemExit(1)
