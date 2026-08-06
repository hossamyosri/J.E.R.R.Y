"""Standalone test for generate_presentation() — produces a real .pptx file."""

import sys
sys.path.insert(0, ".")

from actions.creative_tools import generate_presentation

result = generate_presentation(
    title="Quarterly Business Review",
    sections=[
        {
            "heading": "Revenue Summary",
            "bullets": [
                "Total revenue: $4.2M (up 18% YoY)",
                "Recurring revenue: $3.1M",
                "New contracts signed: 27",
            ],
        },
        {
            "heading": "Key Wins",
            "bullets": [
                "Enterprise deal with Acme Corp ($800K ARR)",
                "Expanded partnership with Globex Inc",
                "Launched self-serve tier — 340 signups in week one",
            ],
        },
        {
            "heading": "Next Quarter Priorities",
            "bullets": [
                "Hire 3 senior engineers",
                "Launch API v2 with webhook support",
                "Reduce onboarding friction — target 40% activation lift",
            ],
        },
    ],
    output_path="test_output.pptx",
)

print(result)

# Validate the file exists and is a real PPTX
from pathlib import Path
from pptx import Presentation

p = Path("test_output.pptx")
if not p.exists():
    print("FAIL: output file not found")
    sys.exit(1)

prs = Presentation(str(p))
slide_count = len(prs.slides)
if slide_count != 4:
    print(f"FAIL: expected 4 slides (1 title + 3 content), got {slide_count}")
    sys.exit(1)

title_text = prs.slides[0].shapes.title.text
if "Quarterly Business Review" not in title_text:
    print(f"FAIL: title slide text wrong: {title_text!r}")
    sys.exit(1)

print(f"PASS: {slide_count} slides, title='{title_text}', file={p.resolve()}")
