"""Reject noise-only repeats; keep uncertain or locally changed images."""
import io
import numpy as np
from PIL import Image, ImageFilter

def pixels(data):
    im=Image.open(io.BytesIO(data)).convert("RGB")
    # Retain substantial detail, rather than the old 9x8 fingerprint.
    if im.width>960:
        im=im.resize((960,round(im.height*960/im.width)))
    return np.asarray(im.filter(ImageFilter.GaussianBlur(0.7)),dtype=np.float32)

def same_view(first,second):
    a,b=pixels(first),pixels(second)
    if a.shape!=b.shape:return False
    difference=np.abs(a-b)
    # Exposure/color changes are useful training evidence.
    if np.max(np.abs(a.mean(axis=(0,1))-b.mean(axis=(0,1))))>2:
        return False
    local=difference.max(axis=2)
    if float(np.percentile(local,99.5))>8:return False
    # Any substantial local change wins over overall similarity.
    for y in range(0,local.shape[0]-7,4):
        for x in range(0,local.shape[1]-7,4):
            if float(local[y:y+8,x:x+8].mean())>6:return False
    return float(local.mean())<2
