from PIL import Image, ImageDraw

def render(S):
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r = int(S * 0.22)
    d.rounded_rectangle([0, 0, S - 1, S - 1], radius=r, fill=(30, 224, 122, 255))  # brand green
    # play triangle (dark), slightly right of center
    cx, cy = S * 0.55, S * 0.5
    w = S * 0.24
    tri = [(cx - w * 0.75, cy - w), (cx - w * 0.75, cy + w), (cx + w, cy)]
    d.polygon(tri, fill=(10, 11, 13, 255))
    return img

base = render(256)
base.save("assets/clipper.ico", sizes=[(16,16),(32,32),(48,48),(64,64),(128,128),(256,256)])
render(64).save("web/static/favicon.ico", sizes=[(16,16),(32,32),(48,48)])
base.save("icon_preview.png")
print("icons written")
