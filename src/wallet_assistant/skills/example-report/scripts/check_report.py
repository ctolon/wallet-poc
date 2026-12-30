"""Checks a status report: python3 check_report.py report.md"""

import sys

SECTIONS, MAX_POINTS = ("Done", "Next", "Risks"), 5


def problems(text: str) -> list[str]:
    points: dict[str, int] = {}
    current = ""
    for line in text.splitlines():
        found = next((s for s in SECTIONS if line.strip("#* :") == s), None)
        if found:
            current = found
            points[found] = 0
        elif current and line.lstrip().startswith(("- ", "* ")):
            points[current] += 1
    out = [f"{s}: {n} points, at most {MAX_POINTS}" for s, n in points.items() if n > MAX_POINTS]
    return out if points else ["no section Done, Next or Risks"]


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as file:
        found = problems(file.read())
    print("\n".join(found) or "ok")
    sys.exit(bool(found))
