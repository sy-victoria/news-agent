"""Small valid screenshot fixture with visible foreground pixels."""

from io import BytesIO

from PIL import Image


def screenshot_png() -> bytes:
    image = Image.new("RGB", (16, 16), "white")
    for position in range(4, 12):
        image.putpixel((position, 8), (0, 0, 0))
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()
