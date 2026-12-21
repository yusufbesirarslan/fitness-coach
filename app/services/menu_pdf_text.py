"""Read a few text pages of an untrusted PDF in a supervised local process."""
import io
import sys


MAX_PAGES = 6
MAX_BYTES = 2_000_000
MAX_TEXT = 40_000


def extract(data):
    import pdfplumber
    from pdfminer.pdfpage import PDFPage
    from pdfplumber.page import Page

    if len(data) > MAX_BYTES or not data.startswith(b"%PDF-"):
        return ""
    result = []
    remaining = MAX_TEXT
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        pages = PDFPage.create_pages(pdf.doc)
        for index, page in enumerate(pages, 1):
            if index > MAX_PAGES or remaining <= 0:
                break
            parsed = Page(pdf, page, page_number=index)
            try:
                fragment = (parsed.extract_text(x_tolerance=2, y_tolerance=3) or "")[:remaining]
            finally:
                parsed.close()
            result.append(fragment)
            remaining -= len(fragment) + 1
    return "\n".join(result)


if __name__ == "__main__":
    # The parent enforces a hard wall-clock deadline and supplies no credentials.
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (384 * 1024**2, 384 * 1024**2))
    sys.stdout.write(extract(sys.stdin.buffer.read(MAX_BYTES + 1)))
