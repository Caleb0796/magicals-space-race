"""Offline test: .venv/bin/python durable/test_worker.py"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import worker

def test_adapter_and_mapping():
    q = worker.build_request("https://x/", "tok", "wf1", 3, {"a": 1}, "k")
    assert q["url"] == "https://x/workflows/wf1/transitions/3" and q["headers"]["Idempotency-Key"] == "k"
    assert worker.M1_STATE["ORBITED"] == "ARRIVED" and worker.M1_STATE["LAUNCH_SENT"] == "LAUNCHED"

if __name__ == "__main__":
    test_adapter_and_mapping(); assert worker.demo() == 0; print("ok")
