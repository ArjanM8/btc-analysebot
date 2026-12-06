import pandas as pd

VOL_INDEX = {"calm": 0, "normal": 1, "wild": 2}
DAY_MS = 86_400_000


def expected_state(rules_label: str, n_states: int) -> str:
    """Which model state corresponds to the volatility of a rules label (B1 = calmest).

    Only the volatility axis is comparable: the model has no separate trend axis.
    """
    vol = VOL_INDEX[rules_label.split("/")[1]]
    position = (0, (n_states - 1) // 2, n_states - 1)[vol]  # calmest / middle / wildest state
    return f"B{position + 1}"


def agreement(rules: pd.Series, hmm: pd.Series, n_states: int) -> dict:
    """Share of bars on which the model state follows the volatility of the rules.

    Windows (30 and 365 days) are None if the history is shorter than the window.
    """
    same = pd.Series([expected_state(r, n_states) == h for r, h in zip(rules, hmm)], index=rules.index)
    last = int(same.index[-1])

    def window(days: int):
        if int(same.index[0]) > last - days * DAY_MS:
            return None
        return float(same[same.index >= last - days * DAY_MS].mean())

    return {"now": bool(same.iloc[-1]), "d30": window(30), "d365": window(365),
            "all": float(same.mean()), "n_states": n_states}
