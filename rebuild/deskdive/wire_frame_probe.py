"""Credential-free Gemini wire image presence diagnostic for synthetic QA only.

Do not retain an image, raw body, or digest in the test report. Byte changes
are diagnostic only, never evidence of an observed goal or an exact frame ID.
"""
import base64, hashlib, struct


def frame_receipt(messages, previous=None, mime="image/jpeg"):
    images = []
    media_count = 0
    for i, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        for part in message.get("parts", []):
            if not isinstance(part, dict):
                continue
            image = part.get("inlineData")
            if isinstance(image,dict):media_count+=1
            if (isinstance(image, dict) and image.get("mimeType") == mime
                    and isinstance(image.get("data"), str) and image["data"]):
                if mime == "image/png":
                    try:
                        png=base64.b64decode(image["data"],validate=True)
                        if not 24<=len(png)<=6*1024*1024 or png[:8]!=b"\x89PNG\r\n\x1a\n" or png[12:16]!=b"IHDR":
                            continue
                        w,h=struct.unpack(">II",png[16:24])
                        if not 0<w<=1280 or not 0<h<=1280:continue
                    except (ValueError,struct.error):continue
                images.append((i, image["data"]))
    if mime=="image/png" and media_count!=len(images):
        return previous,"unexpected_or_invalid_media",False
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
    # Probe checks the bounded PNG envelope, not pixel decode or a GUI goal.
    # Full lossless decode and RGB equality are tested by Rust.
    png=base64.b64encode(b"\x89PNG\r\n\x1a\n"+struct.pack(">I",13)+b"IHDR"+struct.pack(">II",2,2)).decode()
    png_part={"inlineData":{"mimeType":"image/png","data":png}}
    assert frame_receipt([message(png_part)],mime="image/png")[1:]==("first",True)
    assert frame_receipt([message(png_part,part("jpeg"))],mime="image/png")[1:]==("unexpected_or_invalid_media",False)
    assert frame_receipt([message(part("jpeg"))],mime="image/png")[1:]==("unexpected_or_invalid_media",False)
    print("Gemini frame receipt: nine synthetic cases passed")
