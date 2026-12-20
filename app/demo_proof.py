"""Fictional proof for the disposable demo only. Never read a visitor's camera or GPS."""
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from random import Random

from PIL import Image, ImageDraw


def jpeg(data):
    with Image.open(BytesIO(data)) as image:
        image.thumbnail((480, 360))
        stream = BytesIO()
        image.convert("RGB").save(stream, "JPEG", quality=78, optimize=True)
        return stream.getvalue()


@lru_cache(maxsize=1)
def doorstep():
    return jpeg((Path(__file__).resolve().parents[1] / "src/demo-photos/doorstep.webp").read_bytes())


@lru_cache(maxsize=16)
def signature(style):
    """Draw fictional pen strokes without storing a real person's signature."""
    rng = Random(style)
    ink = ("#253655", "#223d87", "#202739")[style % 3]
    image = Image.new("RGB", (560, 150), "white")
    pen = ImageDraw.Draw(image)
    points = [(28, 91), (54, 48), (93, 18), (107, 23), (97, 53),
              (56, 113), (93, 76), (126, 61), (119, 93)]
    x = 119
    for index in range(9):
        width = rng.randint(25, 39)
        high = rng.randint(18, 40) if index in (1, 5) else rng.randint(52, 76)
        low = rng.randint(83, 101)
        points.extend([(x + width, high), (x + width + 4, high + 3),
                       (x + width // 2, low - 6), (x + width, low)])
        x += width
    points.extend([(520, 48), (355, 92), (106, 130), (246, 96), (518, 105)])
    # Round the joins into a continuous pen trace.
    for _ in range(3):
        points = [((1-t)*a[0]+t*b[0], (1-t)*a[1]+t*b[1])
                  for a, b in zip(points, points[1:]) for t in (.25, .75)]
    pen.line(points, fill=ink, width=4, joint="curve")
    stream = BytesIO()
    image.save(stream, "PNG", optimize=True)
    return stream.getvalue()


def location(db, eid, driver, stamp):
    rng = Random(eid)
    db.execute("""INSERT INTO delivery_log_delivery_locations
                  (entity_id,driver_id,latitude,longitude,accuracy,recorded_at,captured_at)
                  VALUES (?,?,?,?,?,?,?)""",
               (eid, driver, round(33.49 + rng.uniform(-.025, .025), 6),
                round(-80.86 + rng.uniform(-.025, .025), 6), rng.randint(4, 16), stamp, stamp))
