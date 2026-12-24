"""QR codes for tests, created with zxing-cpp."""
import numpy as np
import zxingcpp
from PIL import Image


def make(text):
    code = zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.QRCode)
    a = np.asarray(zxingcpp.write_barcode_to_image(code, scale=5, add_quiet_zones=True))
    return Image.fromarray(a).convert("RGB")
