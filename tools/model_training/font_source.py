"""The exact OFL font families used in the original experiments."""
from pathlib import Path
import functools
from PIL import ImageFont
ROOT = Path(__file__).resolve().parent
FONT_SPLITS={
    'train':['roboto','robotomono','ibmplexmono','atkinsonhyperlegible','barlow','sharetechmono'],
    'cal':['oswald','anton'],
    'test':['oxanium','spacegrotesk'],
}
@functools.lru_cache(maxsize=256)
def font(name,size): return ImageFont.truetype(str(ROOT/'fonts'/(name+'.ttf')),size)
