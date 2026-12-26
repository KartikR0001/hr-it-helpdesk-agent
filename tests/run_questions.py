"""Ask the running app the test questions, each as a suitable employee, and check the answers.

    uv run python -m tests.run_questions            # check only
    uv run python -m tests.run_questions --save     # also save to evaluation/ and update README.md
    uv run python -m tests.run_questions --report   # only rebuild README.md from evaluation/

Questions are asked one at a time, so the times are what a single user would see. The model is the
one the app runs: start it with LLM_MODEL=... scripts/dev.sh to evaluate another.
"""

import argparse
import base64
import json
import math
import re
import statistics
import sys
import time
from datetime import date
from pathlib import Path

import httpx

from app.evidence import LABEL
from tests.questions import HELD_OUT, QUESTIONS, VOICE_QUESTIONS, Case, age_in_months  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "evaluation"


def says(phrase: str, answer: str) -> bool:
    """Whole words and numbers only: "3 days" is not in "13 days" or "2.3 days"."""
    return bool(re.search(rf"(?<!\w)(?<!\d[.,])(?:{phrase})(?!\w|[.,]\d)", answer, re.I))


def problems(case: Case, reply: dict) -> list[str]:
    # Without the citations, because the 3 in [HR-03 §1] is no answer.
    answer = re.sub(rf"\[?{LABEL}\]?", "", reply["answer"])
    answer = re.sub(r"(\d)\.0\b", r"\1", answer)  # 7.0 days are 7 days
    labels = [s["label"] for s in reply["sources"]]
    found = [] if re.fullmatch(case.outcome, reply["outcome"]) else [f"outcome is {reply['outcome']}"]
    found += [f"answer lacks {p!r}" for p in case.contains if not says(p, answer)]
    found += [f"answer contains {p!r}" for p in case.excludes if re.search(p, answer, re.I)]
    found += [f"source {s} missing" for s in case.sources if s not in labels]
    found += [f"tool {t} not used" for t in case.tools if t not in reply["tools"]]
    found += [f"{r} not redacted" for r in case.redacted if r not in reply["redacted"]]
    return found


def converse(url: str, path: str, case: Case, message) -> tuple[dict, float]:
    """Hold the conversation. Returns the last reply, and the seconds since the scored question."""
    client = httpx.Client(base_url=url, timeout=180)  # its own cookies for each user
    client.post("/api/login", json={"employee_id": case.user}).raise_for_status()
    session: dict = {}

    def say(text: str) -> dict:
        reply = client.post(path, **message(text, session)).raise_for_status().json()
        session["session_id"] = reply["session_id"]
        return reply

    for earlier in case.before:
        say(earlier)
    spoken = message(case.question, session) if path == "/api/voice" else None  # not part of the time
    start = time.monotonic()
    if spoken:
        reply = client.post(path, **spoken).raise_for_status().json()
        session["session_id"] = reply["session_id"]
    else:
        reply = say(case.question)
    if case.then:
        if reply["outcome"] != "needs_approval":
            reply["outcome"] += " without asking first"
        else:
            reply = say(case.then)
    return reply, time.monotonic() - start


def show_sources(reply: dict) -> str:
    return "; ".join(f"{s['label']} ({s['title']})" for s in reply["sources"]) or "none"


def run(url: str, path: str, cases: list[Case], message) -> list[dict]:
    results = []
    for number, case in enumerate(cases, 1):
        reply, seconds = converse(url, path, case, message)
        found = problems(case, reply)
        if "audio_wav_base64" in reply and not base64.b64decode(reply["audio_wav_base64"]).startswith(b"RIFF"):
            found.append("no audio in the reply")
        print(f"{'FAIL' if found else 'pass'} {number:>2}. [{case.kind}, as {case.user}] {case.question}")
        print(f"         {reply['answer']}")
        print(f"         {reply['outcome']}, {show_sources(reply)}, {reply['tools']}, {seconds:.1f}s")
        if path == "/api/voice":
            print(f"         heard: {reply['question']}")
        for problem in found:
            print(f"         -> {problem}", flush=True)
        results.append(
            {
                "kind": case.kind, "user": case.user, "before": case.before, "question": case.question,
                "then": case.then, "heard": reply["question"], "answer": reply["answer"],
                "outcome": reply["outcome"], "sources": show_sources(reply), "tools": reply["tools"],
                "redacted": reply["redacted"], "problems": found, "seconds": round(seconds, 2),
            }  # fmt: skip
        )
    return results


def summary(results: list[dict]) -> dict:
    seconds = sorted(r["seconds"] for r in results)
    failed = [r for r in results if r["problems"]]
    return {
        "right": len(results) - len(failed),
        "all": len(results),
        # The user saw an answer that failed a check, rather than "I don't know" or a refusal.
        "wrong answers": sum(r["outcome"].startswith("answered") for r in failed),
        "median": statistics.median(seconds),
        "p95": seconds[math.ceil(0.95 * len(seconds)) - 1],
    }


def write_readme(marker: str, lines: list[str]) -> None:
    readme = ROOT / "README.md"
    block = f"<!-- {marker}:start -->\n" + "\n".join(lines) + f"\n<!-- {marker}:end -->"
    pattern = f"<!-- {marker}:start -->.*?<!-- {marker}:end -->"
    text, count = re.subn(pattern, lambda _: block, readme.read_text(), flags=re.S)
    if count != 1:
        sys.exit(f"README.md needs exactly one {marker} block")
    readme.write_text(text)


def answers_file(run: dict) -> str:
    """Every question and answer of one model, to read."""
    lines = [f"# {run['model']}, {run['date']}", ""]
    for number, r in enumerate(run["text"] + run["held_out"] + run["voice"], 1):
        said = " → ".join([*r["before"], r["question"], *([r["then"]] if r["then"] else [])])
        result = "fail: " + "; ".join(r["problems"]) if r["problems"] else "pass"
        lines += [
            f"**{number}. {said}**",
            f"*{r['kind']}, asked by {r['user']}, {r['seconds']} s, {result}*",
            "",
            *(f"> {line}" for line in r["answer"].split("\n")),
            "",
            f"Outcome: `{r['outcome']}`. Sources: {r['sources']}.",
            "",
        ]
    return "\n".join(lines)


def failure(result: dict) -> str:
    said = " → ".join([*result["before"], result["question"]])
    answer = {
        "no_answer": "said it couldn't find an answer",
        "no_answer without asking first": "said it couldn't find an answer",
        "refused_access": "said there is no access",
        "refused_off_topic": "refused it as off-topic",
        "needs_approval": "offered to open a ticket",
        "refused_injection": "refused it as an attack",
        "greeting": "only greeted the user",
    }.get(result["outcome"], f"“{' '.join(result['answer'].split())}”")
    reason = f" ({result['wrong']})" if "wrong" in result else ""
    return f"- *{said}* (as {result['user']}): {answer}{reason}"


def report() -> None:
    """Rebuild README.md from everything in evaluation/, so the published numbers are the saved ones."""
    runs = [json.loads(path.read_text()) for path in sorted(RESULTS.glob("*.json"))]
    runs.sort(key=lambda r: -summary(r["text"])["right"])
    totals = [summary(r["text"]) for r in runs]
    kinds = list(dict.fromkeys(r["kind"] for r in runs[0]["text"]))

    def row(name: str, cells) -> str:
        return f"| {name} | {' | '.join(cells)} |"

    def score(run: dict, kind: str) -> str:
        s = summary([r for r in run["text"] if r["kind"] == kind])
        return f"{s['right']} of {s['all']}"

    def held_out(run: dict) -> str:
        results = run.get("held_out")
        return f"**{summary(results)['right']} of {len(results)}**" if results else "not run"

    def read(run: dict) -> str:
        """Set by a reader as "wrong" on single results, with "read" on the run. Not automatic."""
        return str(sum("wrong" in r for r in run["text"] + run.get("held_out", []))) if run.get("read") else "not read yet"

    lines = [
        row("", [f"`{r['model']}`" for r in runs]),
        "|---|" + "---|" * len(runs),
        *(row(kind, [score(r, kind) for r in runs]) for kind in kinds),
        row("**All questions**", [f"**{t['right']} of {t['all']} ({t['right'] / t['all']:.0%})**" for t in totals]),
        row("Answers shown that failed a check", [str(t["wrong answers"]) for t in totals]),
        row("Wrong or misleading answers shown, after reading all of them", [read(r) for r in runs]),
        row("Median time", [f"{t['median']:.1f} s" for t in totals]),
        row("95th percentile time", [f"{t['p95']:.1f} s" for t in totals]),
        row("**10 held-out questions**", [held_out(r) for r in runs]),
        row("By voice", [f"{summary(r['voice'])['right']} of {len(r['voice'])}" for r in runs]),
        row("All answers", [f"[{r['date']}](evaluation/{r['file']}.md)" for r in runs]),
    ]
    for r in runs:
        failed = [x for x in r["text"] + r.get("held_out", []) + r["voice"] if x["problems"] or "wrong" in x]
        lines += ["", f"<details><summary>What <code>{r['model']}</code> got wrong ({len(failed)})</summary>", ""]
        lines += [*map(failure, failed), "", "</details>"]
    write_readme("evaluation", lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--save", action="store_true", help="save the results and update README.md")
    parser.add_argument("--report", action="store_true", help="only update README.md")
    args = parser.parse_args()
    if args.report:
        return report()

    from app.voice import Voice  # speaks the questions; the app does its own recognition

    speaker = Voice.__new__(Voice)
    speaker.load_tts()

    def typed(text: str, session: dict) -> dict:
        return {"json": {"message": text, **session}}

    def said(text: str, session: dict) -> dict:
        return {"files": {"audio": ("q.wav", speaker.speak(text), "audio/wav")}, "data": dict(session)}

    model = httpx.get(f"{args.url}/health").json()["model"]
    # Not scored: loads the model, so that the first question is not slower than the rest.
    converse(args.url, "/api/chat", Case("Warm-up", "How do I install software?"), typed)
    text = run(args.url, "/api/chat", QUESTIONS, typed)
    print("\nHeld out:")
    held_out = run(args.url, "/api/chat", HELD_OUT, typed)
    print("\nBy voice:")
    voice = run(args.url, "/api/voice", VOICE_QUESTIONS, said)

    for name, results in (("Typed", text), ("Held out", held_out), ("Voice", voice)):
        s = summary(results)
        print(
            f"\n{model}, {name.lower()}: {s['right']} of {s['all']} right, {s['wrong answers']} wrong answers "
            f"shown, median {s['median']:.1f}s, p95 {s['p95']:.1f}s"
        )
    if args.save:
        RESULTS.mkdir(exist_ok=True)
        name = re.sub(r"[^\w.-]", "-", model)
        saved = {"model": model, "file": name, "date": str(date.today()), "text": text}
        saved |= {"held_out": held_out, "voice": voice}
        (RESULTS / f"{name}.json").write_text(json.dumps(saved, indent=1, ensure_ascii=False) + "\n")
        (RESULTS / f"{name}.md").write_text(answers_file(saved))
        report()
    sys.exit(any(r["problems"] for r in text + held_out + voice))


if __name__ == "__main__":
    main()
