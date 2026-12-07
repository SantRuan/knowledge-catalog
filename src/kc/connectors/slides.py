"""Google Slides -> {"slides": [{"title", "body", "notes"}]}"""


def _shape_text(element: dict) -> str:
    text = element.get("shape", {}).get("text", {})
    return "".join(t.get("textRun", {}).get("content", "") for t in text.get("textElements", []))


def _element_texts(elements: list[dict]) -> list[tuple[str, str]]:
    out = []
    for el in elements:
        if "elementGroup" in el:
            out.extend(_element_texts(el["elementGroup"].get("children", [])))
            continue
        if "table" in el:
            cells = []
            for row in el["table"].get("tableRows", []):
                cells.append(" | ".join(_shape_text({"shape": c}).strip() for c in row.get("tableCells", [])))
            out.append(("TABLE", "\n".join(cells)))
            continue
        ph = el.get("shape", {}).get("placeholder", {}).get("type", "")
        txt = _shape_text(el).strip()
        if txt:
            out.append((ph, txt))
    return out


def read_presentation(slides_api, presentation_id: str) -> dict:
    pres = slides_api.presentations().get(presentationId=presentation_id).execute()
    slides = []
    for s in pres.get("slides", []):
        texts = _element_texts(s.get("pageElements", []))
        title = next((t for ph, t in texts if ph in ("TITLE", "CENTERED_TITLE")), "")
        body = "\n".join(t for ph, t in texts if ph not in ("TITLE", "CENTERED_TITLE"))
        notes_page = s.get("slideProperties", {}).get("notesPage", {})
        notes = "\n".join(t for ph, t in _element_texts(notes_page.get("pageElements", [])) if ph == "BODY")
        slides.append({"title": title, "body": body, "notes": notes})
    return {"slides": slides}
