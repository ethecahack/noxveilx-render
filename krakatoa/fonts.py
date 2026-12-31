import sys
from fontTools.ttLib import TTFont
src,dst=sys.argv[1:3]
for a,b in (("anton/files/anton-latin-400-normal.woff2","anton"),("barlow-condensed/files/barlow-condensed-latin-600-normal.woff2","label")):
    f=TTFont(f"{src}/{a}"); f.flavor=None; f.save(f"{dst}/{b}.ttf")
