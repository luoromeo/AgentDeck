import ctypes
import sys
from ctypes import wintypes

from PIL import Image

title = sys.argv[1]
out = sys.argv[2] if len(sys.argv) > 2 else "_win.png"

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

u = ctypes.WinDLL("user32", use_last_error=True)
g = ctypes.WinDLL("gdi32", use_last_error=True)
u.FindWindowW.restype = wintypes.HWND
u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]

h = u.FindWindowW(None, title)
print("handle", h)
if not h:
    raise SystemExit("not found")

r = wintypes.RECT()
u.GetWindowRect(h, ctypes.byref(r))
w, ht = r.right - r.left, r.bottom - r.top
print("size", w, ht)

hdc = u.GetWindowDC(h)
mdc = g.CreateCompatibleDC(hdc)
bmp = g.CreateCompatibleBitmap(hdc, w, ht)
g.SelectObject(mdc, bmp)
ok = u.PrintWindow(h, mdc, 2)  # PW_RENDERFULLCONTENT
print("printwindow", ok)


class BIH(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class BMI(ctypes.Structure):
    _fields_ = [("bmiHeader", BIH), ("bmiColors", wintypes.DWORD * 3)]


bmi = BMI()
bmi.bmiHeader.biSize = ctypes.sizeof(BIH)
bmi.bmiHeader.biWidth = w
bmi.bmiHeader.biHeight = -ht
bmi.bmiHeader.biPlanes = 1
bmi.bmiHeader.biBitCount = 32
bmi.bmiHeader.biCompression = 0

buf = ctypes.create_string_buffer(w * ht * 4)
g.GetDIBits(mdc, bmp, 0, ht, buf, ctypes.byref(bmi), 0)

img = Image.frombuffer("RGBA", (w, ht), buf, "raw", "BGRA", 0, 1).convert("RGB")
img.save(out)
print("saved", out, img.size, "extrema", img.getextrema())
