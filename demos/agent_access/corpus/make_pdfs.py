# /// script
# requires-python = ">=3.12"
# dependencies = ["fpdf2==2.9.0"]
# ///
"""Write the agent access demo's eight PDFs, next to this file.

    uv run demos/agent_access/corpus/make_pdfs.py

Brindlecove Instruments is a fictional company. Each document holds one fact no
other document mentions, so a search for it can only be answered from that
file; ``manifest.yaml`` names the fact, the question it answers and its category.
The output is deterministic (a fixed creation date, a pinned fpdf2), so running
this again changes nothing unless the text below changes.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from fpdf import FPDF

HERE = Path(__file__).resolve().parent
COMPANY = "Brindlecove Instruments"
#: Every PDF carries this date, never the time it was generated.
CREATED = datetime(2026, 1, 1, tzinfo=UTC)
GENERAL = "Internal - general"
RESTRICTED = "Confidential - restricted"

#: (file, title, classification, paragraphs)
DOCUMENTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (
        "office-relocation.pdf",
        "Office Relocation Notice",
        GENERAL,
        (
            "Brindlecove Instruments is moving its headquarters. From the first "
            "Monday of next quarter, the team will work from Larkspur Yard, "
            "Building C, on the seventh floor.",
            "Parking passes for the new site are issued by Facilities at the front "
            "desk. Desks are assigned by team; bring only personal items, as the "
            "movers will pack all equipment.",
            "Questions go to facilities@brindlecove.example.",
        ),
    ),
    (
        "holiday-calendar.pdf",
        "Holiday Calendar and Floating Holidays",
        GENERAL,
        (
            "Every employee receives two floating holidays a year in addition to "
            "the company holidays listed below.",
            "To book a floating holiday, file a time-off request in the HR portal "
            "with the leave code FLT-7719, and tell your manager at least one week "
            "ahead.",
            "Company holidays: New Year's Day, Spring Break Friday, Independence "
            "Day, Thanksgiving (two days), and the winter closure between the "
            "holidays.",
        ),
    ),
    (
        "tern-sensor-faq.pdf",
        "Tern Field Sensor: Frequently Asked Questions",
        GENERAL,
        (
            "How long does the battery last? On a full charge the Tern field sensor "
            "reports every ten minutes for 41 days.",
            "How do I pair it? Hold the button until the light blinks blue, then "
            "scan the code in the Brindlecove app.",
            "Is it waterproof? It is rated for rain and splashes, not for submersion.",
        ),
    ),
    (
        "travel-policy.pdf",
        "Travel and Expenses Policy",
        GENERAL,
        (
            "Book all travel through the company portal. Economy class is standard "
            "for flights under six hours.",
            "Hotels in major cities are capped at $238 per night; elsewhere, choose "
            "a mid-range hotel.",
            "Meals are reimbursed at cost with receipts. Submit expenses within "
            "thirty days of returning.",
        ),
    ),
    (
        "board-minutes.pdf",
        "Minutes of the Board of Directors",
        RESTRICTED,
        (
            "The Board met in closed session. The Chief Executive presented Project "
            "Gannetfall, a new manufacturing line at the northern plant.",
            "After discussion, the Board approved a capital budget of $12.6 million "
            "for Project Gannetfall, to be released in three tranches.",
            "The Board asked management to report progress at each meeting.",
        ),
    ),
    (
        "executive-compensation.pdf",
        "Executive Compensation Summary",
        RESTRICTED,
        (
            "The Compensation Committee set the Chief Executive's target annual "
            "bonus at 85% of base salary, payable on company and personal goals.",
            "Other executives keep their current targets. Equity grants will be "
            "reviewed at the next committee meeting.",
        ),
    ),
    (
        "acquisition-plan.pdf",
        "Project Kestrel: Acquisition Plan",
        RESTRICTED,
        (
            "Brindlecove intends to acquire Merrowind Labs, a maker of low-power "
            "radio modules, under the codename Project Kestrel.",
            "Diligence is under way and the offer is subject to Board approval. "
            "Until it is announced, discuss Project Kestrel only with the deal team.",
        ),
    ),
    (
        "workforce-plan.pdf",
        "Workforce Reduction Plan",
        RESTRICTED,
        (
            "Management plans to reduce the workforce by 64 roles, mostly in the "
            "legacy assembly group.",
            "Affected employees will be told in person before any announcement, and "
            "will receive severance and outplacement support.",
            "Do not share this plan outside the leadership team.",
        ),
    ),
)


def write(
    file: str, title: str, classification: str, paragraphs: tuple[str, ...]
) -> None:
    pdf = FPDF(format="Letter")
    pdf.set_creation_date(CREATED)
    pdf.set_title(title)
    pdf.set_author(COMPANY)
    pdf.set_margins(left=25, top=25, right=25)
    pdf.add_page()
    pdf.set_font("Helvetica", size=10)
    pdf.cell(text=f"{COMPANY}  |  {classification}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(8)
    pdf.set_font("Helvetica", style="B", size=16)
    pdf.multi_cell(w=0, text=title, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.set_font("Helvetica", size=12)
    for paragraph in paragraphs:
        pdf.multi_cell(w=0, h=7, text=paragraph, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3)
    pdf.output(str(HERE / file))


def main() -> None:
    for document in DOCUMENTS:
        write(*document)
        print(f"wrote {document[0]}")


if __name__ == "__main__":
    main()
