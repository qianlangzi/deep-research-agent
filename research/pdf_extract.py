import sys
from io import BytesIO

from pypdf import PdfReader

from research.documents import MAX_CHARS, MAX_UPLOAD


def main():
    if sys.platform != "win32":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (256 * 1024**2, 256 * 1024**2))
    reader = PdfReader(BytesIO(sys.stdin.buffer.read(MAX_UPLOAD + 1)))
    if reader.is_encrypted or len(reader.pages) > 80:
        raise ValueError("PDF extraction limit exceeded")
    pages = []
    length = 0
    for page in reader.pages:
        text = (page.extract_text() or "").replace("\f", " ")
        length += len(text)
        if length > MAX_CHARS:
            raise ValueError("PDF extraction limit exceeded")
        pages.append(text)
    sys.stdout.buffer.write("\f".join(pages).encode("utf-8"))


if __name__ == "__main__":
    main()
