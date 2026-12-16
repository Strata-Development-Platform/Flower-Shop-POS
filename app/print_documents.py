"""Shared printable HTML, formatted email bodies and private PDF attachments."""
import base64
from pathlib import Path
import hashlib
import re
from xml.etree import ElementTree as ET

import cssselect2
import tinycss2
import tinyhtml5

if __package__:
    from . import shop_branding
else:
    import shop_branding


def parse(source):
    return tinyhtml5.parse(source, namespace_html_elements=False)


def serialize(root):
    return "<!doctype html>\n" + ET.tostring(root, encoding="unicode", method="html")


def printable_tree(db, source):
    root = parse(source)
    logo = shop_branding.read_logo(db)
    for parent in root.iter():
        for child in list(parent):
            if child.tag == "script" or "print-toolbar" in child.get("class", "").split():
                parent.remove(child)
        for name in list(parent.attrib):
            if name.lower().startswith("on"):
                del parent.attrib[name]
        if parent.tag == "img" and parent.get("src") == shop_branding.LOGO_URL:
            parent.set("src", f"data:{logo['mime']};base64," + base64.b64encode(logo["data"]).decode() if logo else "")
    return root


def printable_html(db, source):
    return serialize(printable_tree(db, source))


def proposal_pdf_source(db, pid, source):
    root = printable_tree(db, source)
    stylesheet = root.find("./head/link[@href='/static/proposal-contract.css']")
    stylesheet.tag = "style"
    stylesheet.attrib.clear()
    stylesheet.text = (Path(__file__).parent / "static" / "proposal-contract.css").read_text(encoding="utf-8")
    for img in root.iter("img"):
        match = re.fullmatch(rf"/api/proposal/{pid}/images/(\d+)", img.get("src", ""))
        if match:
            row = db.execute("""SELECT content_type,image FROM proposal_images
                WHERE proposal_id=? AND id=? AND include_in_contract=1""", (pid, int(match[1]))).fetchone()
            if row is None:
                raise ValueError("A proposal photo is unavailable. Reopen the proposal and try again.")
            img.set("src", f"data:{row['content_type']};base64," + base64.b64encode(row["image"]).decode("ascii"))
    return serialize(root)


def text_content(source):
    root = parse(source)
    main = root.find(".//main")
    if main is None:
        main = root.find("body")
    blocks = {"address", "div", "p", "h1", "h2", "h3", "tr", "dt", "dd", "li", "section", "header", "table"}
    output = []

    def walk(node):
        if node.tag in {"style", "script"}:
            return
        if node.text:
            output.append(node.text)
        for child in node:
            walk(child)
            if child.tail:
                output.append(child.tail)
        if node.tag in blocks:
            output.append("\n")
        elif node.tag in {"td", "th"}:
            output.append(" | ")
        elif node.tag in {"small", "strong"}:
            output.append(" ")
        elif node.tag == "br":
            output.append("\n")
    walk(main)
    return "\n".join(line for raw in "".join(output).splitlines() if (line := " ".join(raw.split()).strip(" |")))


def email_html(source):
    root = parse(source)
    matcher = cssselect2.Matcher()
    css = "\n".join(node.text or "" for node in root.iter("style"))
    # Email clients often remove head styles. Inline the shared typography and tables.
    css += "\nbody {background:white;margin:0;} .print-sheet {box-shadow:none;min-height:0;padding:20px;max-width:760px;}"
    css += "\n.statement-header {height:auto;} .statement-header address {position:static;}"
    css += "\n.statement-header .document-heading {width:auto;display:block;padding:0;} .mailing-address {margin-top:20pt;}"
    for rule in tinycss2.parse_stylesheet(css, skip_comments=True, skip_whitespace=True):
        if rule.type != "qualified-rule":
            continue
        declarations = "".join(f"{item.name}:{tinycss2.serialize(item.value)}{' !important' if item.important else ''};"
                               for item in tinycss2.parse_declaration_list(rule.content, skip_comments=True, skip_whitespace=True)
                               if item.type == "declaration")
        try:
            for selector in cssselect2.compile_selector_list(rule.prelude):
                matcher.add_selector(selector, declarations)
        except cssselect2.SelectorError:
            continue
    # Replace the envelope header's absolute positioning with an email-safe table.
    header = root.find('.//header[@class="statement-header"]')
    if header is not None:
        children = list(header)
        header.tag = "table"
        header.set("role", "presentation")
        for child in children:
            header.remove(child)
        row = ET.SubElement(header, "tr")
        left = ET.SubElement(row, "td", {"style": "width:60%;border:0;padding:0;vertical-align:top"})
        right = ET.SubElement(row, "td", {"style": "width:40%;border:0;padding:0;vertical-align:top"})
        for child in children:
            (right if "document-heading" in child.get("class", "").split() else left).append(child)
    for wrapper in cssselect2.ElementWrapper.from_html_root(root).iter_subtree():
        node = wrapper.etree_element
        styles = "".join(payload for _, _, pseudo, payload in matcher.match(wrapper) if pseudo is None)
        if styles:
            node.set("style", styles + node.get("style", ""))
    images = {}
    for node in root.iter("img"):
        src = node.get("src", "")
        if match := re.fullmatch(r"data:(image/(?:png|jpeg|webp));base64,([A-Za-z0-9+/=]+)", src):
            data = base64.b64decode(match[2], validate=True)
            cid = "pos-image-" + hashlib.sha256(data).hexdigest() + "@pos"
            node.set("src", "cid:" + cid)
            images[cid] = (match[1].split("/", 1)[1], data)
    return serialize(root), images


def set_email_document(message, source, filename, *, plain=None, additional_documents=(), additional_label="unpaid invoice copies with their current balances"):
    html, images = email_html(source)
    introduction = "Please find your document below. A matching PDF is attached for your records."
    if additional_documents:
        introduction += f" Also attached: {len(additional_documents)} {additional_label}."
    message.set_content(introduction + "\n\n" + (plain or text_content(source)))
    root = parse(html)
    body = root.find("body")
    if body is not None:
        intro = ET.Element("p", {"style": "margin:16px 20px;color:#344b40;font:14px Arial,sans-serif;line-height:1.5"})
        intro.text = introduction
        body.insert(0, intro)
    message.add_alternative(serialize(root), subtype="html")
    html_part = message.get_body(preferencelist=("html",))
    digest = hashlib.sha256(source.encode()).hexdigest()[:40]
    document_cid = "pos-document-" + digest + "@pos"
    if images:
        html_part["Content-ID"] = "<" + document_cid + ">"
    for cid, (subtype, data) in images.items():
        html_part.add_related(data, maintype="image", subtype=subtype, cid="<" + cid + ">")
    if images:
        html_part.set_param("type", "text/html")
        html_part.set_param("start", "<" + document_cid + ">")
        html_part.set_boundary("pos-related-" + digest)
    message.set_boundary("pos-alternative-" + digest)
    # Generate PDFs only after email preview validation and outside the database write transaction.
    message._pos_pdf_source = source
    message._pos_pdf_filename = filename
    message._pos_additional_pdfs = list(additional_documents)


def pdf_bytes(source):
    failure = "The PDF could not be created. No email was sent. Ask an administrator to check document generation."
    try:
        from weasyprint import HTML
        from weasyprint.urls import URLFetcher, FatalURLFetchingError
    except (ImportError, OSError) as exc:
        raise ValueError(failure) from exc
    try:
        fetcher = URLFetcher(allowed_protocols={"data"}, allow_redirects=False, fail_on_errors=True)
        data = HTML(string=source, media_type="print", url_fetcher=fetcher).write_pdf()
        if not data.startswith(b"%PDF-"):
            raise ValueError("Invalid PDF output.")
        return data
    except (Exception, FatalURLFetchingError) as exc:
        raise ValueError(failure) from exc


def attach_pdf(message):
    source = getattr(message, "_pos_pdf_source", None)
    if source is None:
        raise ValueError("The printable document is missing. No email was sent.")
    documents = [(source, message._pos_pdf_filename), *getattr(message, "_pos_additional_pdfs", ())]
    rendered = [(filename, pdf_bytes(html)) for html, filename in documents]
    for filename, data in rendered:
        message.add_attachment(data, maintype="application", subtype="pdf", filename=filename)
