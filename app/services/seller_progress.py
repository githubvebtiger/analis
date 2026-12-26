"""Прогресс продажника по пункту за всю историю загрузок: «начало», «недавно», «сейчас» и статус.

Почему так (reports/Прогресс продажника по загрузкам.md): при 3–5 переписках на пункт две соседние загрузки
почти не отличить от случайности, поэтому сравниваем не неделю с неделей, а «недавно» (последние загрузки
вместе) с «началом» (первые загрузки вместе). Статус ставим по вероятности, что доля действительно изменилась,
а не по разнице процентов. Откат — отдельное сравнение «недавно» с уровнем, на котором пункт когда-то улучшился.

Пороги — здесь, одним местом; пересмотреть, когда у продажников наберётся 8–10 загрузок.
Модуль без БД и без ИИ: на вход ряд статистик пункта по загрузкам (upload_stats()["items"][code])."""
from __future__ import annotations

from functools import lru_cache
from math import erf, exp, lgamma, log, sqrt
from typing import Dict, List, Optional

START_N, START_MAX = 8, 4      # «начало»: первые загрузки, пока не наберётся 8 переписок с поводом, не больше 4 загрузок
RECENT_N, RECENT_MAX = 8, 3    # «недавно»: последние загрузки до 8 переписок с поводом, не больше 3 загрузок
SURE_N, LIKELY_N = 6, 3        # твёрдый статус — от 6 переписок с поводом с каждой стороны; «похоже…» — от 3
P_SURE, P_LIKELY = 0.9, 0.8    # вероятность, что доля изменилась: «почти наверняка» и «похоже»
HOLD_PCT = 50                  # сильная сторона «держится», если в каждой загрузке подряд не ниже 50%

# «Недавно» и «до этого» у карточек и «Критериев и фаз»: по две загрузки, а если они маленькие и вместе меньше
# NEAR_CHATS переписок — по три
NEAR_MIN, NEAR_MAX, NEAR_CHATS = 2, 3, 8
# У карточек сравнений на странице много (~17 и колонка команды) — пороги строже, чем у статусов пунктов,
# иначе при неизменной работе 3–4 цветные стрелки на странице загорались бы от шума
P_NEAR_SURE, P_NEAR_LIKELY = 0.975, 0.9
MEAN_SD_FLOOR = 0.5            # разброс оценок не меньше полбалла: у 3 одинаковых «8» разница не «почти наверняка»
TINY_SCORE, TINY_PCT = 0.3, 5  # мельче — «без заметных изменений», какая бы ни была вероятность

_GRID = 1000                   # точек при численном счёте вероятности (точности хватает с запасом)


@lru_cache(maxsize=4096)
def p_lower(y1: int, n1: int, y2: int, n2: int) -> float:
    """Вероятность, что настоящая доля второй выборки (y2 из n2) ниже первой (y1 из n1).
    Обе доли — бета-распределения с нейтральным началом Beta(½, ½) (приор Джеффриса)."""
    def weights(y, n):
        a, b = y + 0.5, n - y + 0.5
        c = lgamma(a + b) - lgamma(a) - lgamma(b)
        w = [exp(c + (a - 1) * log(x) + (b - 1) * log(1 - x)) for x in ((k + 0.5) / _GRID for k in range(_GRID))]
        s = sum(w)
        return [v / s for v in w]
    w1, w2 = weights(y1, n1), weights(y2, n2)
    below2, p = 0.0, 0.0
    for k in range(_GRID):                 # P(p2 < p1) = Σ P(p1 = x) · P(p2 < x)
        p += w1[k] * (below2 + w2[k] / 2)
        below2 += w2[k]
    return p


def _usable(s: dict) -> int:
    """Сколько переписок с поводом загрузки идёт в сравнение. Загрузку, размеченную по прежнему описанию пункта,
    не берём: её доли с новыми несравнимы (на странице она помечена «стар.»)."""
    return 0 if s.get("old") else s["applicable"]


def windows(series: List[dict], j: int):
    """Индексы загрузок (включительно) «начала» и «недавно» на момент загрузки j. У первой загрузки начала нет.
    Сначала набираем «недавно» (до RECENT_N переписок с поводом, не больше RECENT_MAX загрузок; назад — только пока
    «началу» остаётся хотя бы SURE_N), потом «начало» — с первой загрузки, где у пункта был повод, до START_N
    и не больше START_MAX загрузок; если и так меньше SURE_N — добираем дальше, но не заходя в «недавно».
    Когда история длинная, «начало» набрано полностью и дальше не меняется."""
    if j <= 0:
        return None, (j, j)
    prefix = [0]                                  # prefix[k] — переписок с поводом в загрузках до k
    for s in series[:j + 1]:
        prefix.append(prefix[-1] + _usable(s))
    r_from, n = j, _usable(series[j])
    for k in range(j - 1, 0, -1):                 # назад — пока «началу» остаётся хотя бы SURE_N переписок
        if n >= RECENT_N or j - k + 1 > RECENT_MAX or prefix[k] < SURE_N:
            break
        r_from, n = k, n + _usable(series[k])
    s_from = next((k for k in range(r_from) if _usable(series[k])), 0)
    s_end, n = s_from, 0
    for k in range(s_from, r_from):
        s_end, n = k, n + _usable(series[k])
        if n >= START_N or (k - s_from + 1 >= START_MAX and n >= SURE_N):
            break
    return (s_from, s_end), (r_from, j)


def _agg(series: List[dict], w) -> dict:
    a, b = w
    part = series[a:b + 1]
    use = [s for s in part if not s.get("old")]
    return {"yes": sum(s["yes"] for s in use), "applicable": sum(s["applicable"] for s in use),
            "first": a + 1, "last": b + 1, "skipped_old": len(use) < len(part)}


def _worse_prob(kind: str, base: dict, now: dict) -> float:
    """Вероятность, что «now» хуже «base»: у ошибки — доля выше, у сильной стороны — ниже."""
    if kind == "error":
        return p_lower(now["yes"], now["applicable"], base["yes"], base["applicable"])
    return p_lower(base["yes"], base["applicable"], now["yes"], now["applicable"])


def _raw(kind: str, series: List[dict], t: int):
    """Сырой исход сравнения «недавно ↔ начало» на момент t: up | down | maybe_up | maybe_down | same | few | old."""
    ws, wr = windows(series, t)
    if ws is None:
        return None, None, None
    S, R = _agg(series, ws), _agg(series, wr)
    if S["applicable"] < LIKELY_N or R["applicable"] < LIKELY_N:
        # не хватает из-за загрузок по прежнему описанию — так и говорим: поможет переразметка, а не ожидание
        return ("old" if S["skipped_old"] or R["skipped_old"] else "few"), S, R
    bad = _worse_prob(kind, S, R)
    good = _worse_prob(kind, R, S)
    sure = S["applicable"] >= SURE_N and R["applicable"] >= SURE_N
    if sure and good >= P_SURE:
        return "up", S, R
    if sure and bad >= P_SURE:
        return "down", S, R
    if good >= P_LIKELY:
        return "maybe_up", S, R
    if bad >= P_LIKELY:
        return "maybe_down", S, R
    return "same", S, R


def _loads(n: int) -> str:
    return f"{n} загрузки" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else f"{n} загрузок"


def _label(kind: str, code: str, series: List[dict], j: int, S: dict, R: dict, since: Optional[int],
           best_at: Optional[int]) -> Optional[dict]:
    err = kind == "error"
    if code == "rollback":
        return {"code": "rollback", "label": "Откат", "tone": "lose",
                "hint": f"Было лучше с загрузки {best_at}, теперь снова хуже" if best_at else ""}
    if code == "up":
        if since is not None and since < j:
            n = j - since + 1
            return {"code": "holds", "label": f"Держится {_loads(n)}", "tone": "win", "n": n,
                    "hint": f"{'Исправилось' if err else 'Стало лучше'} на загрузке {since + 1} и держится"}
        if err:
            return ({"code": "fixed", "label": "Исправлено", "tone": "win"} if R["yes"] == 0 else
                    {"code": "improving", "label": "Исправляется", "tone": "win"})
        return ({"code": "appeared", "label": "Появилось", "tone": "win"} if S["yes"] == 0 else
                {"code": "better", "label": "Стало лучше", "tone": "win"})
    if code == "down":
        if err:
            return ({"code": "new", "label": "Новая ошибка", "tone": "lose"} if S["yes"] == 0 else
                    {"code": "worse", "label": "Стало хуже", "tone": "lose"})
        return ({"code": "gone", "label": "Пропало", "tone": "lose"} if R["yes"] == 0 else
                {"code": "dropped", "label": "Просело", "tone": "lose"})
    if code == "maybe_up":
        return {"code": "maybe_better", "label": "Похоже, исправляется" if err else "Похоже, лучше", "tone": "muted",
                "hint": "Тенденция есть, но переписок пока мало для твёрдого вывода"}
    if code == "maybe_down":
        return {"code": "maybe_worse", "label": "Похоже, хуже", "tone": "muted",
                "hint": "Тенденция есть, но переписок пока мало для твёрдого вывода"}
    if code == "few":
        return {"code": "few", "label": "Мало данных", "tone": "muted",
                "hint": f"Пока мало переписок, где пункт мог проявиться: нужно хотя бы {LIKELY_N} и в «было», и в «стало»"}
    if code == "old":
        return {"code": "old", "label": "Размечено по разным описаниям", "tone": "muted",
                "hint": "Часть загрузок размечена по прежнему описанию пункта и в сравнение не идёт"}
    # same — заметного изменения нет
    hist = [s for s in series[:j + 1] if s["applicable"]]
    if err:
        k = sum(1 for s in hist if s["yes"])
        if R["yes"] and k >= 2 and 2 * k >= len(hist):
            if k == len(hist):
                return {"code": "repeats", "label": "Повторяется с самого начала", "tone": "lose", "n": k}
            return {"code": "repeats", "label": f"Повторяется в {k} из {len(hist)} загрузок", "tone": "lose", "n": k}
        return None
    n = 0
    for s in reversed(series[:j + 1]):
        if not s["applicable"]:
            continue
        if s["pct"] is not None and s["pct"] >= HOLD_PCT:
            n += 1
        else:
            break
    if n >= 2:
        return {"code": "holds", "label": f"Держится {_loads(n)}", "tone": "win", "n": n}
    return None


def near_windows(sizes: List[int], j: int):
    """«Недавно» — последние NEAR_MIN загрузок по j включительно, «до этого» — NEAR_MIN перед ними (индексы,
    включительно); sizes — сколько переписок в каждой загрузке. Набралось меньше NEAR_CHATS переписок — берём
    ещё одну загрузку (не больше NEAR_MAX), но «недавно» — только пока «до этого» остаётся хотя бы SURE_N.
    У первой загрузки «до этого» нет; при двух загрузках — загрузка №2 против №1, при трёх — №2–3 против №1."""
    if j <= 0:
        return None, (0, 0)

    def back(end: int, floor: int, keep: int) -> int:
        k = max(floor, end - NEAR_MIN + 1)
        while (k > floor and end - k + 1 < NEAR_MAX and sum(sizes[k:end + 1]) < NEAR_CHATS
               and sum(sizes[max(0, k - 1 - NEAR_MAX):k - 1]) >= keep):     # столько достанется «до этого»
            k -= 1
        return k
    r_from = back(j, 1, SURE_N)
    return (back(r_from - 1, 0, 0), r_from - 1), (r_from, j)


_VERDICT = {"better": ("лучше", "win"), "worse": ("хуже", "lose"), "maybe_better": ("похоже, лучше", "muted"),
            "maybe_worse": ("похоже, хуже", "muted"), "same": ("без заметных изменений", "muted"),
            "few": ("мало переписок, чтобы сравнить", "muted")}


def _verdict(p_better: float, p_worse: float, n1: int, n2: int, tiny: bool) -> dict:
    if n1 < LIKELY_N or n2 < LIKELY_N:
        code = "few"
    elif tiny:
        code = "same"
    else:
        sure = n1 >= SURE_N and n2 >= SURE_N
        code = ("better" if sure and p_better >= P_NEAR_SURE else "worse" if sure and p_worse >= P_NEAR_SURE else
                "maybe_better" if p_better >= P_NEAR_LIKELY else "maybe_worse" if p_worse >= P_NEAR_LIKELY else "same")
    label, tone = _VERDICT[code]
    return {"code": code, "label": label, "tone": tone}


def prop_verdict(y1: int, n1: int, y2: int, n2: int, good_up: bool = True) -> dict:
    """Доля «до этого» y1/n1 против «недавно» y2/n2 — та же проверка на случайность, что у статусов пунктов."""
    if not n1 or not n2:
        return _verdict(0, 0, n1, n2, True)
    lower = p_lower(y1, n1, y2, n2)          # «недавно» ниже
    up, down = 1 - lower, lower
    tiny = abs(y2 / n2 - y1 / n1) * 100 < TINY_PCT
    return _verdict(up if good_up else down, down if good_up else up, n1, n2, tiny)


def mean_verdict(before: List[float], now: List[float], good_up: bool = True) -> dict:
    """Средние «до этого» и «недавно» (оценки 0–10): вероятность, что настоящее среднее сдвинулось, — нормальное
    приближение с разбросом не меньше MEAN_SD_FLOOR."""
    n1, n2 = len(before), len(now)
    if n1 < 2 or n2 < 2:
        return _verdict(0, 0, n1, n2, True)

    def var(xs):
        m = sum(xs) / len(xs)
        return max(sum((x - m) ** 2 for x in xs) / (len(xs) - 1), MEAN_SD_FLOOR ** 2)
    d = sum(now) / n2 - sum(before) / n1
    se = sqrt(var(before) / n1 + var(now) / n2)
    p_up = 0.5 * (1 + erf(d / se / sqrt(2)))
    return _verdict(p_up if good_up else 1 - p_up, 1 - p_up if good_up else p_up, n1, n2, abs(d) < TINY_SCORE)


def _rate(kind: str, w: dict) -> float:
    """Доля «в плохую сторону»: у ошибки — с ошибкой, у сильной стороны — без неё. Чем меньше, тем лучше."""
    r = w["yes"] / w["applicable"]
    return r if kind == "error" else 1 - r


def _cases(n: int) -> str:
    return f"{n} случай" if n % 10 == 1 and n % 100 != 11 else (
        f"{n} случая" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else f"{n} случаев")


def item_progress(kind: str, series: List[dict], j: int, critical: bool = False,
                  sizes: Optional[List[int]] = None) -> Dict:
    """Пункт с поправкой на критичность: у критичной ошибки (seller_taxonomy.CRITICAL) важен каждый случай —
    был хоть один «недавно», статус «N случаев недавно» вместо доли и вероятностей. Иначе — как _item_progress.
    sizes — переписок в каждой загрузке: по ним near_windows берёт «недавно»; для критичных обязателен."""
    pr = _item_progress(kind, series, j)
    if critical and series and 0 <= j < len(series):
        # поштучно сопоставимость долей не нужна: считаем и загрузки, размеченные по прежнему описанию
        _, (a, b) = near_windows(sizes, j)
        n = sum(s["yes"] for s in series[a:b + 1])
        if n:
            where = f"в загрузке {a + 1}" if a == b else f"в загрузках {a + 1}–{b + 1}"
            pr["status"] = {"code": "critical", "label": f"{_cases(n)} {where}", "tone": "lose", "n": n,
                            "hint": "Критичная ошибка: важен каждый случай, поэтому считаем поштучно, а не долей"}
    return pr


def _item_progress(kind: str, series: List[dict], j: int) -> Dict:
    """Всё по пункту на момент загрузки j: статус, «начало», «недавно», «сейчас».
    Идём по истории с первой загрузки: так находим, с какой загрузки улучшение держится и был ли откат.
    best — лучший уровень «недавно» после твёрдого улучшения; откат — «недавно» или последняя загрузка
    почти наверняка хуже него. Неуверенные шаги («похоже, лучше», мало данных) отсчёт «держится» не сбрасывают."""
    best, best_at, since, code, S, R = None, None, None, None, None, None
    for t in range(1, j + 1):
        code, S, R = _raw(kind, series, t)
        last = series[t]
        last_w = {"yes": last["yes"], "applicable": _usable(last)}
        if best is not None and (
                (code not in ("few", "old") and R["applicable"] >= SURE_N and _worse_prob(kind, best, R) >= P_SURE)
                or (last_w["applicable"] >= LIKELY_N and _worse_prob(kind, best, last_w) >= P_SURE)):
            code, since = "rollback", None          # уровень «best» помним: откат держится, пока не вернётся к нему
        elif code == "up":
            if since is None:
                since, best_at = t, t + 1
            if best is None or (R["applicable"] >= SURE_N and _rate(kind, R) < _rate(kind, best)):
                best = R
        elif code in ("maybe_up", "few", "old") and since is not None:
            pass                                    # неуверенно — улучшение не отменяем
        else:
            since = None
    if j <= 0 or code is None:
        return {"status": None, "start": None, "recent": None, "now": series[j] if series else None}
    if code == "maybe_up" and since is not None:
        code = "up"                                 # твёрдое улучшение было, сейчас просто меньше переписок
    return {"status": _label(kind, code, series, j, S, R, since, best_at), "start": S, "recent": R, "now": series[j]}


# Порядок групп в таблице: сначала то, что требует внимания
ORDER = {"critical": -1, "rollback": 0, "repeats": 1, "new": 2, "worse": 2, "gone": 2, "dropped": 2, "maybe_worse": 3,
         "maybe_better": 4, "fixed": 5, "improving": 5, "appeared": 5, "better": 5, "holds": 6}
