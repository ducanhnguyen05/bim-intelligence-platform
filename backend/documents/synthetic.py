"""Small synthetic PDFs with known content, for tests and the opt-in Harbour document demo (no dependencies).

All text is original and fictitious ("Harbour Synthetic Equipment Co." does not exist). Nothing here reads a real
manual. Fonts are the standard Helvetica with WinAnsi encoding, so Finnish letters (ä, ö) and units (m³, °C) work.
"""

from __future__ import annotations

import io
import zlib


def _esc(s: str) -> bytes:
    b = s.encode("cp1252")
    return b.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


class Page:
    def __init__(self):
        self.ops: list[bytes] = []
        self.image: tuple[int, int, bytes] | None = None

    def text(self, x: int, y: int, s: str, size: int = 10, bold: bool = False) -> Page:
        font = b"F2" if bold else b"F1"
        self.ops.append(b"BT /%s %d Tf %d %d Td (" % (font, size, x, y) + _esc(s) + b") Tj ET")
        return self

    def lines(self, x: int, y: int, rows: list[str], size: int = 10, step: int = 16) -> Page:
        for s in rows:
            self.text(x, y, s, size)
            y -= step
        return self

    def rect(self, x: int, y: int, w: int, h: int) -> Page:
        self.ops.append(b"%d %d %d %d re S" % (x, y, w, h))
        return self

    def scan(self, x: int = 50, y: int = 300, w: int = 500, h: int = 300) -> Page:
        """A gray raster that looks like scanned lines of text but contains no text objects."""
        self.image = _scan_like(w, h)
        self.ops.append(b"q %d 0 0 %d %d %d cm /Im1 Do Q" % (w, h, x, y))
        return self


def _scan_like(w: int, h: int) -> tuple[int, int, bytes]:
    rows = []
    for yy in range(h):
        row = bytearray(b"\xff" * w)
        if (yy // 14) % 2 == 0 and 20 < yy < h - 20:
            x = 30
            while x < w - 30:
                word = 12 + (x * 7 + yy // 14 * 13) % 40
                row[x : min(x + word, w - 30)] = b"\x28" * (min(x + word, w - 30) - x)
                x += word + 9
        rows.append(bytes(row))
    return w, h, b"".join(rows)


def pdf(
    pages: list[Page], title: str = "Synthetic test document", labels: list[tuple[int, str]] | None = None
) -> bytes:
    """Serialise pages into a valid PDF 1.7 file. `labels`: page label ranges, e.g. [(0, "/r"), (1, "/D")]."""
    objs: list[bytes] = []

    def add(b: bytes) -> int:
        objs.append(b)
        return len(objs)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    bold = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    parts = []
    for p in pages:
        res = b"/Font << /F1 %d 0 R /F2 %d 0 R >>" % (font, bold)
        if p.image:
            w, h, data = p.image
            z = zlib.compress(data)
            head = b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceGray " % (w, h)
            head += b"/BitsPerComponent 8 /Filter /FlateDecode /Length %d >>\nstream\n" % len(z)
            res += b" /XObject << /Im1 %d 0 R >>" % add(head + z + b"\nendstream")
        content = b"\n".join(p.ops)
        parts.append((res, add(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")))
    pages_id = len(objs) + len(pages) + 1
    kids = [
        add(
            b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 595 842] /Resources << %s >> /Contents %d 0 R >>"
            % (pages_id, res, c)
        )
        for res, c in parts
    ]
    kid_refs = b" ".join(b"%d 0 R" % k for k in kids)
    assert add(b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kid_refs, len(kids))) == pages_id
    cat = b"<< /Type /Catalog /Pages %d 0 R" % pages_id
    if labels:
        nums = b" ".join(b"%d << /S %s >>" % (i, s.encode()) for i, s in labels)
        cat += b" /PageLabels << /Nums [" + nums + b"] >>"
    info = add(b"<< /Title (" + _esc(title) + b") /Producer (BIM platform synthetic fixtures) >>")
    catalog = add(cat + b" >>")
    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objs) + 1,
        catalog,
        info,
        xref,
    )
    return bytes(out)


MAKER = "Harbour Synthetic Equipment Co. (demo)"


def manual(unit: str = "AHU-H1", revision: str = "B", filter_months: int = 6, maker: str = MAKER) -> bytes:
    """A four-page bilingual O&M manual: cover (label i), safety, maintenance table, troubleshooting."""
    head = f"{maker} - {unit} operation and maintenance manual"
    cover = Page().text(50, 720, maker, 12, True).text(50, 690, f"{unit} air handling unit", 20, True)
    cover.lines(50, 660, ["Operation and maintenance manual", "Käyttö- ja huolto-ohje"], 14, 20)
    cover.text(50, 600, f"Document HSE-OM-{unit}, revision {revision}, 2026-12-01")
    safety = (
        Page().text(50, 805, head, 8).text(270, 30, "Page 1", 8).text(50, 760, "1 Safety / 1 Turvallisuus", 14, True)
    )
    safety.lines(
        50,
        730,
        [
            "Isolate the unit at the safety switch before opening any service door.",
            "Wait two minutes after isolation: the fans run down and the heater cools.",
            "- Wear gloves when you handle used filters.",
            "",
            "Kytke kone jännitteettömäksi turvakytkimestä ennen huolto-oven avaamista.",
            "Odota kaksi minuuttia: puhaltimet pysähtyvät ja lämmityspatteri jäähtyy.",
            "- Käytä käsineitä, kun käsittelet käytettyjä suodattimia.",
        ],
    )
    table = Page().text(50, 805, head, 8).text(270, 30, "Page 2", 8)
    table.text(50, 760, "2 Maintenance schedule / Huoltotaulukko", 14, True)
    cols = [50, 230, 380, 450, 545]
    rows = [
        ["Task", "Component code", "Interval", "Unit"],
        ["Replace supply air filter", "F7-592x592-H1", str(filter_months), "months"],
        ["Check fan bearing", "FAN-EC-450", "12", "months"],
        ["Clean heat recovery wheel", "HRW-1200", "12", "months"],
    ]
    for i, r in enumerate(rows):
        y = 730 - i * 22
        for j, cell in enumerate(r):
            table.text(cols[j] + 4, y - 15, cell, 9, i == 0)
            table.rect(cols[j], y - 22, cols[j + 1] - cols[j], 22)
    table.lines(
        50,
        620,
        [
            "Nominal air flow 1,25 m³/s at +18 °C supply temperature.",
            f"Tuloilmasuodattimen vaihto {filter_months} kuukauden välein. Painehäviö enintään 150 Pa.",
        ],
    )
    trouble = Page().text(50, 805, head, 8).text(270, 30, "Page 3", 8).text(50, 760, "3 Troubleshooting", 14, True)
    trouble.text(310, 760, "3 Vianetsintä", 14, True)
    left = ["If the supply air fan does not start,", "check the safety switch and the frost alarm."]
    right = ["Jos tuloilmapuhallin ei käynnisty,", "tarkista turvakytkin ja jäätymissuojahälytys."]
    trouble.lines(50, 730, left).lines(310, 730, right)
    return pdf([cover, safety, table, trouble], f"{unit} O&M manual rev {revision}", labels=[(0, "/r"), (1, "/D")])


def warranty(unit: str, valid_from: str, valid_until: str, issuer: str = MAKER) -> bytes:
    p = Page().text(50, 760, "Warranty certificate / Takuutodistus", 16, True)
    p.lines(
        50,
        720,
        [
            f"Equipment: {unit}",
            f"Issued by: {issuer}",
            f"Warranty period: {valid_from} - {valid_until}",
            f"Takuuaika: {valid_from} - {valid_until}",
            "The warranty requires maintenance as described in the O&M manual.",
            "Takuu edellyttää huoltoa käyttö- ja huolto-ohjeen mukaisesti.",
        ],
    )
    return pdf([p], f"{unit} warranty certificate")


def datasheet(code: str, lines: list[str]) -> bytes:
    p = Page().text(50, 760, f"Datasheet {code}", 16, True).lines(50, 720, lines)
    return pdf([p], f"Datasheet {code}")


def leaflet(heading: str, lines: list[str], title: str | None = None) -> bytes:
    """One page with a heading and lines of text."""
    return pdf([Page().text(50, 760, heading, 16, True).lines(50, 720, lines)], title or heading)


def scanned(pages: int = 1) -> bytes:
    """Image-only pages (a scan without OCR): no searchable text."""
    return pdf([Page().scan() for _ in range(pages)], "Scanned document")


def mixed() -> bytes:
    """Text page, image-only page, page with a little text and an image."""
    a = Page().text(50, 760, "Commissioning report CR-AHU-H1-001 / Käyttöönottopöytäkirja", 12, True)
    a.text(50, 730, "Measured supply air flow 1,22 m³/s; extract air flow 1,18 m³/s.")
    c = Page().text(50, 760, "Signed copy below.").scan()
    return pdf([a, Page().scan(), c], "Commissioning report")


def many_pages(n: int, text: str = "Page {n} of a long synthetic document.") -> bytes:
    return pdf([Page().text(50, 760, text.format(n=i + 1)) for i in range(n)], "Long synthetic document")


def encrypted(source: bytes, user_password: str = "", owner_password: str = "synthetic-owner") -> bytes:  # noqa: S107
    """Encrypt with pypdf (RC4-128). With an empty user password the file opens without one, but it is still refused."""
    from pypdf import PdfReader, PdfWriter

    w = PdfWriter(clone_from=PdfReader(io.BytesIO(source)))
    w.encrypt(user_password=user_password, owner_password=owner_password, algorithm="RC4-128")
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()
