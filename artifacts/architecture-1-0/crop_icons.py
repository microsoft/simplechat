# crop_icons.py
# Cuts the service icons out of the original architecture.png and makes their white background transparent.
# Usage: python crop_icons.py ARCH_PNG OUT_DIR
import sys, os
from PIL import Image, ImageChops

src, out = sys.argv[1], sys.argv[2]
os.makedirs(out, exist_ok=True)
im = Image.open(src).convert('RGB')

BOXES = {
    'users': (440, 25, 522, 100),
    'front-door': (436, 165, 526, 248),
    'content-safety': (356, 274, 428, 344),
    'redis': (180, 305, 272, 374),
    'doc-intel': (183, 432, 267, 518),
    'video-indexer': (185, 575, 267, 663),
    'log-analytics': (180, 715, 270, 805),
    'app-insights': (33, 715, 103, 793),
    'storage': (180, 856, 270, 930),
    'search': (695, 295, 785, 368),
    'cosmos': (695, 435, 787, 506),
    'app-service': (436, 567, 527, 658),
    'speech': (695, 573, 785, 663),
    'agents': (703, 715, 777, 799),
    'graph': (917, 570, 1005, 648),
    'function': (1065, 567, 1155, 645),
    'sql': (920, 707, 990, 793),
    'apis': (915, 850, 1000, 935),
    'openai': (190, 990, 280, 1080),
    'model-chat': (300, 1060, 375, 1130),
    'model-embed': (445, 1060, 520, 1130),
    'model-image': (590, 1060, 665, 1130),
}

for name, box in BOXES.items():
    c = im.crop(box)
    # alpha from distance to white: pure white -> transparent, soft edges kept
    r, g, b = c.split()
    mn = ImageChops.darker(ImageChops.darker(r, g), b)
    alpha = mn.point(lambda v: 0 if v >= 248 else min(255, int((255 - v) * 255 / 40)))
    rgba = c.convert('RGBA')
    rgba.putalpha(alpha)
    bbox = alpha.point(lambda v: 255 if v > 30 else 0).getbbox()
    if bbox:
        rgba = rgba.crop(bbox)
    rgba = Image.alpha_composite(Image.new('RGBA', rgba.size, (255, 255, 255, 255)), rgba).convert('RGB')
    rgba.save(os.path.join(out, name + '.png'))
    print(name, rgba.size)
