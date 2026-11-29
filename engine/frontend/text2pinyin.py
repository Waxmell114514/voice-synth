"""最简前端：汉字文本 → 带调拼音（本调）+ 停顿记号。

只用 vendor/ 下的 pypinyin（MIT 许可，含其自带的字和词拼音词典，见 specs/g0-seed.md）。
标点转为停顿记号：逗号类 "<sp>"，句末类 "<sil>"。非汉字非标点的字符忽略。
"""
import os, sys, re

_VENDOR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")


def _load_pypinyin():
    mod = sys.modules.get("pypinyin")
    if mod is not None and not os.path.abspath(mod.__file__).startswith(_VENDOR):
        raise RuntimeError("非引擎内置的 pypinyin 已被导入；引擎只能使用 engine/frontend/vendor 下的副本")
    if _VENDOR not in sys.path:
        sys.path.insert(0, _VENDOR)
    import pypinyin
    assert os.path.abspath(pypinyin.__file__).startswith(_VENDOR)
    return pypinyin


_HAN = re.compile(r"[一-鿿]+")
_SHORT = set("，、；：,;:")
_LONG = set("。！？!?.…")


def _apply_yi_bu_sandhi(chars, pys):
    """标准普通话“一 / 不”音系变调通则（纯语音学规则，与具体文本无关）：
    - “不”在去声（4）前变阳平（bu2）；
    - “一”在非句末/非序数（前非“第”）位置：去声前变阳平（yi2），阴平/阳平/上声前变去声（yi4）。"""
    out = list(pys)
    n = len(chars)
    for i in range(n - 1):
        nxt_tone = out[i + 1][-1] if out[i + 1] and out[i + 1][-1].isdigit() else "5"
        if chars[i] == "不" and out[i] == "bu4" and nxt_tone == "4":
            out[i] = "bu2"
        elif chars[i] == "一" and out[i] == "yi1":
            prev_ch = chars[i - 1] if i > 0 else ""
            if prev_ch in ("第", "初") or chars[i + 1] in "一二三四五六七八九十零〇":
                continue
            if nxt_tone == "4":
                out[i] = "yi2"
            elif nxt_tone in ("1", "2", "3"):
                out[i] = "yi4"
    return out


def text_to_tokens(text):
    pp = _load_pypinyin()
    out = []
    for m in re.finditer(r"[一-鿿]+|[，、；：,;:。！？!?.…]", text):
        s = m.group(0)
        if s in _SHORT:
            out.append("<sp>")
        elif s in _LONG:
            out.append("<sil>")
        else:
            py = pp.lazy_pinyin(s, style=pp.Style.TONE3, neutral_tone_with_five=True)
            py = [p if p[-1].isdigit() else p + "5" for p in py]
            if len(py) == len(s):
                py = _apply_yi_bu_sandhi(s, py)
            out += py
    return out
