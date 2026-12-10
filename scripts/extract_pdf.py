
from pathlib import Path
import pymupdf

# Locate the PDF relative to this Python script
pdf_path = Path(__file__).parent / "data" / "books.pdf"

if not pdf_path.exists():
    raise FileNotFoundError(f"PDF not found: {pdf_path}")

# Open PDF and extract text
with pymupdf.open(pdf_path) as doc:

    print(f"PDF: {pdf_path.name}")
    print(f"Total pages: {len(doc)}")

    all_text = []

    for page_number, page in enumerate(doc, start=1):

        text = page.get_text("text", sort=True)

        print(f"\n{'=' * 40}")
        print(f"PAGE {page_number}")
        print(f"Characters extracted: {len(text)}")
        print(f"{'=' * 40}")

        if text.strip():
            print(text[:1500])
        else:
            print("No selectable text found.")

        all_text.append(
            f"\n--- PAGE {page_number} ---\n{text}"
        )

# Save extracted text to a file
output_path = pdf_path.parent / "extracted_books.txt"

output_path.write_text(
    "\n".join(all_text),
    encoding="utf-8"
)

print(f"\nSaved extracted text to: {output_path}")
