"""Пакетный живой прогон: несколько реальных диалогов из PDF → транскрипт → прод /live/analyze.

Печатает по каждому диалогу: фаза, состояние, next_step и варианты — чтобы видеть,
следуют ли ответы сценарию (порядок хода + ответ на конкретные реплики клиента).
"""
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.vk_parser import load_vk_pdf
from app.services.llm_analysis import build_transcript
CODE = "O6QALEonac49xGnMJstH39pgBKFHAUd-chCW3rG5C1A"
URL = f"http://185.237.206.142:8082/a/{CODE}/live/analyze"

PICK = [
    "VK Александр Грачев 2026-05-13 04-15.pdf",
    "VK Дмитрий Филиппов 2026-05-13 04-19.pdf",
    "VK Никита Васильев 2026-12-22 17-44.pdf",
]


def post(text: str) -> dict:
    body = json.dumps({"text": text}).encode("utf-8")
    req = urllib.request.Request(URL, data=body, headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    names = sys.argv[1:] or PICK
    for name in names:
        path = ROOT / "data" / "dialogs" / name      # переписки лежат в data/dialogs
        if not path.exists():
            path = ROOT / name                        # запасной путь: корень репозитория
        if not path.exists():
            print(f"== {name}: нет файла")
            continue
        chat = load_vk_pdf(path)
        transcript = build_transcript(chat)
        print(f"\n===== {name} (сообщений: {len(chat.messages)}) =====")
        try:
            r = post(transcript)
        except Exception as exc:
            print("  ОШИБКА запроса:", exc)
            continue
        print("  phase:", r.get("phase"), "| state:", r.get("state"))
        print("  next_step:", r.get("next_step"))
        print("  anchor:", r.get("anchor"))
        for i, v in enumerate(r.get("variants") or [], 1):
            print(f"  variant {i}: {v.get('text')}")
            print(f"      why: {v.get('why')}")


if __name__ == "__main__":
    main()