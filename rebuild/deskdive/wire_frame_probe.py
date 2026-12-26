"""Credential-free Gemini wire image presence diagnostic for synthetic QA only.

Do not retain an image, raw body, or digest in the test report. Byte changes
are diagnostic only, never evidence of an observed goal or an exact frame ID.
"""
import hashlib


def frame_receipt(messages, previous=None):
    images = []
    for i, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        for part in message.get("parts", []):
            if not isinstance(part, dict):
                continue
            image = part.get("inlineData")
            if (isinstance(image, dict) and image.get("mimeType") == "image/jpeg"
                    and isinstance(image.get("data"), str) and image["data"]):
                images.append((i, image["data"]))
    current = None
    if len(images) == 1:
        current = hashlib.sha256(images[0][1].encode("ascii", "replace")).digest()
    latest = bool(len(images) == 1 and images[0][0] == len(messages) - 1)
    category = ("missing" if not images else "multiple" if len(images) != 1 else
                "not_last_message" if not latest else "first" if previous is None else
                "same_bytes" if current == previous else "different_bytes")
    return current if current is not None else previous, category, latest


if __name__ == "__main__":
    part = lambda data: {"inlineData": {"mimeType": "image/jpeg", "data": data}}
    message = lambda *parts: {"parts": list(parts)}
    old, cat, ok = frame_receipt([message(part("synthetic-a"))])
    assert cat == "first" and ok
    assert frame_receipt([message(part("synthetic-a"))], old)[1:] == ("same_bytes", True)
    assert frame_receipt([message(part("synthetic-b"))], old)[1:] == ("different_bytes", True)
    assert frame_receipt([message()], old)[1:] == ("missing", False)
    assert frame_receipt([message(part("a")), message(part("b"))], old)[1:] == ("multiple", False)
    assert frame_receipt([message(part("a")), message()], old)[1:] == ("not_last_message", False)
    print("Gemini frame receipt: six synthetic cases passed")
