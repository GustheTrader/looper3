"""
VALIDATION OF THE FUNDING-CARRY SLEEVE (long spot / short perpetual, BTC+ETH 50/50, Deribit funding)

  K1 source        stored hourly funding == Deribit's live API for a sample window; Deribit's own 8-hour rate equals the
                   sum of the last 8 hourly rates (so summing hourly rates per day is the right daily funding)
  K2 second venue  the same rule on Hyperliquid funding (2023+): correlation and level vs Deribit
  K3 regulated     CME bitcoin / ether futures (BTC=F, ETH=F) vs spot: the annualised futures basis a US investor can
                   lock in with a cash-and-carry, monthly, compared with Deribit funding; a CME carry estimate
  K4 entry/exit    the perp's premium over spot at the moments the sleeve switches (Hyperliquid 'premium' field):
                   the hidden cost of each switch beyond fees
  K5 sensitivity   switch cost 0.1 / 0.2 / 0.5% and on-threshold 0 / 2 / 4% over T-bills
  K6 tail risk     worst funding week while the sleeve was on; largest BTC/ETH rallies (collateral a USD-margined short
                   perp would need); crisis periods (Mar 2020, May 2021, 2022 Luna/FTX)
  K7 statistics    excess return over T-bills, t-stat, by year, correlation with the core and with BTC
Writes results/CARRY_validation.json
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "leaps_vix"))
sys.path.insert(0, str(HERE.parent / "momentum"))
import study_carry as sc  # noqa: E402

OUT, DATA = HERE / "results", HERE / "data"


def get(url, body=None):
    for k in range(4):
        try:
            req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                         headers={"Content-Type": "application/json"} if body else {})
            return json.loads(urllib.request.urlopen(req, timeout=60).read())
        except Exception:  # noqa: BLE001
            time.sleep(2 ** (k + 1))
    raise RuntimeError(url)


def ann_stats(r, rf):
    ex = (r - rf).dropna()
    eq = (1 + r.dropna()).cumprod()
    return {"cagr": float(eq.iloc[-1] ** (252 / len(eq)) - 1), "excess_ann": float(ex.mean() * 252),
            "sharpe": float(ex.mean() / ex.std() * np.sqrt(252)) if ex.std() > 0 else 0.0,
            "t_stat": float(ex.mean() / ex.std() * np.sqrt(len(ex))) if ex.std() > 0 else 0.0,
            "max_dd": float((eq / eq.cummax() - 1).min())}


def main():
    out = {}
    C = pd.read_csv(OUT / "CARRY_daily.csv", index_col=0, parse_dates=True)
    st = sc.START
    rf = C.rf

    # ---- K1 source
    t1 = int((pd.Timestamp.now(tz="UTC").normalize() - pd.Timedelta(days=10)).timestamp() * 1000); t0 = t1 - 4 * 86_400_000
    r = get(f"https://www.deribit.com/api/v2/public/get_funding_rate_history?instrument_name=BTC-PERPETUAL&start_timestamp={t0}&end_timestamp={t1}")["result"]
    live = pd.DataFrame(r); live.index = pd.to_datetime(live.timestamp, unit="ms", utc=True)
    h = pd.read_csv(DATA / "funding_deribit_btc_hourly.csv", index_col=0, parse_dates=True)
    j = live[["interest_1h"]].join(h.f1h, how="inner")
    s8 = live.interest_1h.rolling(8).sum()
    out["K1_source"] = {"hours_compared": int(len(j)), "max_abs_diff_stored_vs_live": float((j.interest_1h - j.f1h).abs().max()),
                        "interest_8h_equals_sum_of_8_hourly": bool(s8.corr(live.interest_8h) > 0.999 and (s8 - live.interest_8h).abs().median() < 1e-7),
                        "corr_8h": float(s8.corr(live.interest_8h)), "median_abs_diff_8h": float((s8 - live.interest_8h).abs().median()),
                        "max_abs_diff_8h": float((s8 - live.interest_8h).abs().max())}
    out["K0_access"] = {"deribit_us_residents": "not allowed (Deribit restricted-jurisdictions list; Coinbase help: US institutions prohibited)",
                        "us_route": "CME cash-and-carry: hold spot bitcoin / ether (or spot ETFs) and short CME futures (K3)"}

    # ---- K2 Hyperliquid
    F = sc.funding_on_days(C.index, rf)
    hl = {}
    for k in ["btc", "eth"]:
        a, b = F[f"deribit_{k}"], F[f"hl_{k}"]
        x = pd.concat([a, b], axis=1).dropna()
        r_hl, _ = sc.carry_leg(b, rf)
        r_db, _ = sc.carry_leg(a, rf)
        sl = slice("2023-06-01", None)
        hl[k] = {"corr_daily": float(x.corr().iloc[0, 1]), "deribit_ann": float(x.iloc[:, 0].mean() * 252), "hyperliquid_ann": float(x.iloc[:, 1].mean() * 252),
                 "carry_rule_on_deribit": ann_stats(r_db.loc[sl], rf.loc[sl]), "carry_rule_on_hyperliquid": ann_stats(r_hl.loc[sl], rf.loc[sl])}
    out["K2_second_venue"] = hl

    # ---- K3 CME basis
    import yfinance as yf
    cme = {}
    for fut, spot, start in [("BTC=F", "BTC-USD", "2018-01-01"), ("ETH=F", "ETH-USD", "2021-03-01")]:
        dd = yf.download([fut, spot], start=start, progress=False, auto_adjust=False)["Close"].dropna()
        ratio = dd[fut] / dd[spot] - 1
        # days to the CME expiry (last Friday of the month; after it, next month's)
        def last_friday(ts):
            m_end = ts + pd.offsets.MonthEnd(0)
            return m_end - pd.Timedelta(days=(m_end.weekday() - 4) % 7)
        exp = pd.Series([last_friday(t) if t <= last_friday(t) else last_friday(t + pd.offsets.MonthBegin(1)) for t in ratio.index], index=ratio.index)
        dte = (exp - ratio.index.to_series()).dt.days.clip(lower=1)
        basis_ann = (ratio * 365 / dte).where(dte >= 7)
        m = basis_ann.resample("ME").median()
        k = "btc" if fut.startswith("BTC") else "eth"
        fd = F[f"deribit_{k}"].resample("ME").mean() * 252
        jj = pd.concat([m, fd], axis=1, keys=["cme_basis", "deribit_funding"]).dropna()
        # CME carry estimate: at the start of each month, if basis beats T-bills by 2%, hold spot + short future to expiry
        rows = []
        for mo, g in ratio.groupby(ratio.index.to_period("M")):
            g0 = g.iloc[:3]
            if len(g0) < 2:
                continue
            b0 = float(g0.median())
            d0 = int(dte.loc[g0.index].median())
            ann = b0 * 365 / max(d0, 1)
            rf_m = float(rf.loc[str(mo)].sum()) if str(mo) in rf.index.to_period("M").astype(str) else 0.0
            on = ann - rf_m * 12 > 0.02
            rows.append({"month": str(mo), "basis_ann": ann, "on": bool(on), "ret": (b0 - 0.002) if on else rf_m, "rf": rf_m})
        R = pd.DataFrame(rows).set_index("month")
        yrs = len(R) / 12
        cme[fut] = {"months": int(len(R)), "median_basis_ann": float(m.median()), "mean_basis_ann": float(m.mean()),
                    "corr_with_deribit_funding_monthly": float(jj.corr().iloc[0, 1]),
                    "cme_carry_cagr": float((1 + R.ret).prod() ** (1 / yrs) - 1), "cme_carry_excess_ann": float((R.ret - R.rf).mean() * 12),
                    "pct_months_on": float(R.on.mean()),
                    "by_year_basis": {int(y): float(v) for y, v in m.groupby(m.index.year).mean().items()},
                    "note": "Yahoo daily closes: CME settles about 3 hours before the crypto daily close, so single days are noisy; monthly medians used"}
    out["K3_cme_basis"] = cme

    # ---- K4 entry/exit premium at switches (Hyperliquid premium, 2023+)
    prem = {}
    for coin in ["BTC", "ETH"]:
        t = int(pd.Timestamp("2023-05-12", tz="UTC").timestamp() * 1000); rows = []
        while True:
            res = get("https://api.hyperliquid.xyz/info", {"type": "fundingHistory", "coin": coin, "startTime": t})
            if not res:
                break
            rows += [(x["time"], float(x["premium"])) for x in res]
            if res[-1]["time"] + 1 <= t or len(res) < 10:
                break
            t = res[-1]["time"] + 1
            time.sleep(0.15)
        p = pd.Series(dict(rows)); p.index = pd.to_datetime(p.index, unit="ms", utc=True).tz_convert(None)
        pd_ = p.groupby(p.index.normalize()).mean()
        on = C[f"on_{coin.lower()}"]
        sw = on.diff().fillna(0) != 0
        at = pd_.reindex(on.index[sw]).dropna()
        prem[coin] = {"switches_since_2023": int(len(at)), "mean_abs_premium_at_switch": float(at.abs().mean()),
                      "median_abs_premium_all_days": float(pd_.abs().median()), "p95_abs_premium": float(pd_.abs().quantile(0.95))}
    out["K4_entry_exit_premium"] = {"by_coin": prem, "assumed_cost_per_switch": sc.CARRY_COST,
                                    "fees_typical": "spot ~0.10% + perp taker ~0.05% per side"}

    # ---- K5 sensitivity
    sens = {}
    for cost in [0.001, 0.002, 0.005]:
        for thr in [0.0, 0.02, 0.04]:
            legs = [sc.carry_leg(F[f"deribit_{k}"], rf, cost, thr)[0] for k in ["btc", "eth"]]
            rr = (0.5 * legs[0] + 0.5 * legs[1]).loc[st:]
            sens[f"cost {cost:.1%} | on above T-bills +{thr:.0%}"] = {"full": ann_stats(rr, rf.loc[st:]), "2021-26": ann_stats(rr.loc["2021":], rf.loc["2021":])}
    out["K5_sensitivity"] = sens

    # ---- K6 tail risk
    car = C.carry.loc[st:]
    wk = (1 + car).rolling(5).apply(np.prod, raw=True) - 1
    px = pd.read_csv(HERE.parent / "leaps_vix" / "data" / "hard_assets_adj_d.csv", index_col=0, parse_dates=True)[["BTC-USD", "ETH-USD"]].loc["2019-05":]
    rally = {c: {"max_1d": float(px[c].pct_change().max()), "max_7d": float((px[c] / px[c].shift(7) - 1).max()),
                 "max_30d": float((px[c] / px[c].shift(30) - 1).max())} for c in px}
    crises = {"COVID crash (Mar 2020)": ("2020-03-01", "2020-03-31"), "May 2021 crypto crash": ("2021-05-10", "2021-05-31"),
              "Luna (May 2022)": ("2022-05-05", "2022-05-31"), "FTX (Nov 2022)": ("2022-11-01", "2022-11-30")}
    out["K6_tail"] = {"worst_week": float(wk.min()), "worst_week_end": str(wk.idxmin().date()), "worst_day": float(car.min()),
                      "days_negative_funding_while_on": int(((C.fund_btc < 0) & (C.on_btc > 0)).loc[st:].sum() + ((C.fund_eth < 0) & (C.on_eth > 0)).loc[st:].sum()),
                      "largest_rallies": rally,
                      "collateral_note": "a USD-margined short perp loses as price rises; to ride out the largest 7-day rally without liquidation it needs collateral of roughly that rally plus maintenance margin. Deribit's inverse (coin-margined) perp shorted against held coin does not face this.",
                      "crises": {k: float((1 + car.loc[a:b]).prod() - 1) for k, (a, b) in crises.items()}}

    # ---- K7 statistics
    D = pd.read_csv(OUT / "CF_daily.csv", index_col=0, parse_dates=True)
    btc = px["BTC-USD"].pct_change().reindex(D.index)
    x = pd.concat([D.carry - D.rf, D.core - D.rf, btc], axis=1, keys=["carry", "core", "btc"]).loc["2019-06":].dropna()
    yr = (1 + car).groupby(car.index.year).prod() - 1
    tb = (1 + rf.loc[st:]).groupby(rf.loc[st:].index.year).prod() - 1
    out["K7_stats"] = {"since_2019_05": ann_stats(car, rf.loc[st:]), "2019-20": ann_stats(car.loc[:"2020"], rf.loc[st:"2020"]),
                       "2021-26": ann_stats(car.loc["2021":], rf.loc["2021":]), "2024-26": ann_stats(car.loc["2024":], rf.loc["2024":]),
                       "corr_with_core": float(x.corr().loc["carry", "core"]), "corr_with_btc": float(x.corr().loc["carry", "btc"]),
                       "by_year": {int(k): {"carry": float(v), "tbills": float(tb[k])} for k, v in yr.items()}}
    (OUT / "CARRY_validation.json").write_text(json.dumps(out, indent=1, default=float))
    print(json.dumps(out, indent=1, default=float))


if __name__ == "__main__":
    main()
