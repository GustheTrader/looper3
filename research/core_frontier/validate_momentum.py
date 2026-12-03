"""
VALIDATION OF THE MOMENTUM LONG/SHORT SLEEVE

The sleeve (study_portfolio.py): Ken French's top-decile minus bottom-decile momentum portfolios (value-weighted,
prior return t-12..t-2), daily series, minus 0.84%/yr trading cost and 0.5%/yr borrow, scaled to 12% volatility
(trailing 126-day vol, known the day before, leverage capped at 2x).

  M1 source        the parsed file is the VALUE-weighted block; values match the raw zip
  M2 formation     French's DAILY file re-forms the deciles every day. An investor rebalances monthly. Compare the
                   daily-formed spread with French's MONTHLY-formed spread (separate file) over the same months.
  M3 consistency   monthly-formed decile spread vs French's UMD factor
  M4 look-ahead    the volatility scale uses data up to the prior day (perturbation test)
  M5 rebuild       independent long/short built from S&P 500 stocks (top vs bottom 10% by 12-2 momentum, monthly,
                   equal weight), with its actual turnover -> realistic cost. Survivorship caveat: today's members only,
                   each from its 'Date added'.
  M6 ETF proxy     MTUM (momentum ETF) minus SPY, 2013+: how a small account would hold it
  M7 crash risk    worst months / years of the raw spread and of the vol-scaled sleeve (1932, 2009, 2020 ...)
  M8 costs         sensitivity to trading cost and borrow
  M9 margin        gross exposure implied by the vol scaling vs the margin model's fixed allowance
Writes results/MOM_validation.json
"""
from __future__ import annotations

import io
import json
import sys
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).parent
MD = HERE.parent / "momentum" / "data"
OUT = HERE / "results"
TC_YR, BORROW = 2 * 12 * 0.35 * 10e-4, 0.005          # the sleeve's cost assumptions


def sleeve(wml_d, tc=TC_YR, borrow=BORROW):
    net = wml_d - tc / 252 - borrow / 252
    vol = net.rolling(126, min_periods=60).std().shift(1) * np.sqrt(252)
    scale = (0.12 / vol).clip(upper=2.0)
    return net * scale, scale


def stats(r, per=252):
    r = r.dropna()
    eq = (1 + r).cumprod()
    return {"cagr": float(eq.iloc[-1] ** (per / len(r)) - 1), "vol": float(r.std() * np.sqrt(per)),
            "sharpe": float(r.mean() / r.std() * np.sqrt(per)), "max_dd": float((eq / eq.cummax() - 1).min()),
            "t_stat": float(r.mean() / r.std() * np.sqrt(len(r)))}


def main():
    out = {}
    d = pd.read_csv(MD / "mom10_d.csv", index_col=0, parse_dates=True)
    m = pd.read_csv(MD / "mom10_m.csv", index_col=0, parse_dates=True)
    umd = pd.read_csv(MD / "ff_mom_m.csv", index_col=0, parse_dates=True).iloc[:, 0]
    rf_d = pd.read_csv(MD / "rf_daily.csv", index_col=0, parse_dates=True)["RF"]

    # ---- M1 source block
    raw = urllib.request.urlopen("https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/10_Portfolios_Prior_12_2_Daily_CSV.zip", timeout=90).read()
    txt = zipfile.ZipFile(io.BytesIO(raw)).read(zipfile.ZipFile(io.BytesIO(raw)).namelist()[0]).decode("latin-1")
    lines = txt.splitlines()
    first_title = next(l.strip() for l in lines if "Weighted" in l)
    row = next(l for l in lines if l.startswith("20200316"))
    vals = [float(x) / 100 for x in row.split(",")[1:]]
    out["M1_source"] = {"first_block": first_title, "construction": next(l.strip() for l in lines if "constructed" in l),
                        "parsed_matches_raw_2020_03_16": bool(np.allclose(d.loc["2020-03-16"].values, vals, atol=1e-9))}

    # ---- M2 daily-formed vs monthly-formed
    wml_d = d["Hi PRIOR"] - d["Lo PRIOR"]
    wml_d_m = (1 + d["Hi PRIOR"]).resample("ME").prod() - (1 + d["Lo PRIOR"]).resample("ME").prod()
    wml_m = (m["Hi PRIOR"] - m["Lo PRIOR"])
    wml_m.index = wml_m.index + pd.offsets.MonthEnd(0)
    j = pd.concat([wml_d_m, wml_m], axis=1, keys=["daily_formed", "monthly_formed"]).dropna()
    per = {}
    for lab, sl in {"1927-2026": slice(None, None), "1963-2026": slice("1963", None), "2000-2026": slice("2000", None),
                    "2015-10..2020": slice("2015-10", "2020-12"), "2021-26": slice("2021", None)}.items():
        x = j.loc[sl]
        per[lab] = {"daily_formed_ann": float(x.daily_formed.mean() * 12), "monthly_formed_ann": float(x.monthly_formed.mean() * 12),
                    "gap_ann": float((x.daily_formed - x.monthly_formed).mean() * 12), "corr": float(x.corr().iloc[0, 1])}
    out["M2_formation"] = per

    # ---- M3 vs UMD
    u = umd.copy(); u.index = u.index + pd.offsets.MonthEnd(0)
    k = pd.concat([wml_m, u], axis=1, keys=["decile_spread", "umd"]).dropna()
    out["M3_vs_UMD"] = {"corr": float(k.corr().iloc[0, 1]), "decile_ann": float(k.decile_spread.mean() * 12), "umd_ann": float(k.umd.mean() * 12)}

    # ---- M4 look-ahead
    s0, sc0 = sleeve(wml_d)
    t0 = wml_d.loc["2009-04-01":].index[0]
    bumped = wml_d.copy(); bumped[t0] = 0.5
    _, sc1 = sleeve(bumped)
    nxt = wml_d.index[wml_d.index.get_loc(t0) + 1]
    out["M4_lookahead"] = {"scale_same_day_unchanged": bool(sc1[t0] == sc0[t0]), "scale_next_day_changes": bool(sc1[nxt] != sc0[nxt])}

    # ---- M5 independent stock-level rebuild (S&P 500, monthly, equal weight)
    px = pd.read_csv(MD / "sp500_close_d.csv", index_col=0, parse_dates=True)
    cons = pd.read_csv(MD / "sp500_constituents.csv")
    added = dict(zip(cons.Symbol.str.replace(".", "-", regex=False), pd.to_datetime(cons["Date added"], errors="coerce")))
    pm = px.resample("ME").last()
    mom = pm.shift(1) / pm.shift(12) - 1                          # 12-2 momentum, known at month end
    ret = pm.pct_change(fill_method=None)
    rows, prev_l, prev_s, turn = [], set(), set(), []
    for t in pm.index[13:]:
        prev = pm.index[pm.index.get_loc(t) - 1]
        sc = mom.loc[prev].dropna()
        sc = sc[[c for c in sc.index if added.get(c) is not None and added[c] <= prev]]   # member at formation date
        if len(sc) < 100:
            continue
        n = max(int(len(sc) * 0.10), 10)
        L, S = set(sc.nlargest(n).index), set(sc.nsmallest(n).index)
        r = ret.loc[t]
        rows.append({"date": t, "long": r[list(L)].mean(), "short": r[list(S)].mean(), "n": n})
        if prev_l:
            turn.append(0.5 * (len(L ^ prev_l) / n + len(S ^ prev_s) / n))
        prev_l, prev_s = L, S
    R = pd.DataFrame(rows).set_index("date")
    R["ls"] = R.long - R.short
    to = float(np.mean(turn))
    ls_net = R.ls - 2 * to * 0.0010 - BORROW / 12
    jj = pd.concat([R.ls, wml_m], axis=1, keys=["sp500", "french"]).dropna()
    out["M5_sp500_rebuild"] = {"period": [str(R.index[0].date()), str(R.index[-1].date())], "stocks_per_leg_avg": float(R.n.mean()),
                               "monthly_turnover_per_leg": to, "implied_cost_yr_at_10bp": float(2 * to * 12 * 0.0010),
                               "gross_ann": float(R.ls.mean() * 12), "net_ann": float(ls_net.mean() * 12),
                               "net_sharpe": float(ls_net.mean() / ls_net.std() * np.sqrt(12)),
                               "corr_with_french_monthly": float(jj.corr().iloc[0, 1]),
                               "net_ann_2021_26": float(ls_net.loc["2021":].mean() * 12), "french_ann_same_months": float(jj.french.mean() * 12),
                               "note": "today's S&P 500 members only (deleted stocks missing): survivorship bias, mostly on the short side"}

    # ---- M5b large caps only, no survivorship bias: French 6 portfolios (size x momentum), big-cap winners - big-cap losers
    def french_daily(name):
        z = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(f"https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/{name}", timeout=90).read()))
        t_ = z.read(z.namelist()[0]).decode("latin-1").splitlines()
        h = next(i for i, l in enumerate(t_) if l.startswith(","))
        rows_ = []
        for l in t_[h + 1:]:
            if not l[:8].strip().isdigit():
                break
            rows_.append(l.split(","))
        df_ = pd.DataFrame([r[1:] for r in rows_], index=pd.to_datetime([r[0].strip() for r in rows_], format="%Y%m%d"),
                           columns=[c.strip() for c in t_[h].split(",")[1:]]).astype(float) / 100
        return df_, t_[h]
    six, hdr = french_daily("6_Portfolios_ME_Prior_12_2_Daily_CSV.zip")
    big_cols = [c for c in six.columns if c.upper().startswith("BIG")]
    bh = [c for c in big_cols if "HI" in c.upper()][0]; bl = [c for c in big_cols if "LO" in c.upper()][0]
    big = six[bh] - six[bl]
    sb, _ = sleeve(big)
    out["M5b_big_caps"] = {"columns": [bh, bl], "construction": "value-weighted, big = above NYSE median size; top 30% minus bottom 30% by 12-2 momentum",
                           "raw_ann_2000_26": float(big.loc["2000":].mean() * 252), "raw_ann_2021_26": float(big.loc["2021":].mean() * 252),
                           "corr_with_decile_spread": float(pd.concat([big, wml_d], axis=1).dropna().corr().iloc[0, 1]),
                           "scaled_sleeve": {"2000-2026": stats(sb.loc["2000":]), "2015-10..2020": stats(sb.loc["2015-10":"2020"]), "2021-2026": stats(sb.loc["2021":]),
                                             "1963-2026": stats(sb.loc["1963":])}}

    # ---- M6 ETF proxy
    import yfinance as yf
    e = yf.download(["MTUM", "SPY"], start="2013-04-01", progress=False, auto_adjust=True)["Close"].pct_change().dropna()
    spread = e.MTUM - e.SPY
    jx = pd.concat([spread, wml_d], axis=1, keys=["mtum_spy", "wml"]).dropna()
    out["M6_etf_proxy"] = {"corr_daily_with_wml": float(jx.corr().iloc[0, 1]), "mtum_minus_spy_ann": float(spread.mean() * 252),
                           "wml_ann_same_days": float(jx.wml.mean() * 252), "mtum": stats(e.MTUM), "spy": stats(e.SPY)}

    # ---- M7 crash risk
    mm = (1 + s0).resample("ME").prod() - 1
    raw_m = wml_d_m
    yr_raw = (1 + wml_d).groupby(wml_d.index.year).prod() - 1
    yr_s = (1 + s0).groupby(s0.index.year).prod() - 1
    out["M7_crashes"] = {"raw_worst_months": {str(k.date())[:7]: float(v) for k, v in raw_m.nsmallest(5).items()},
                         "scaled_worst_months": {str(k.date())[:7]: float(v) for k, v in mm.nsmallest(5).items()},
                         "raw_worst_years": {int(k): float(v) for k, v in yr_raw.nsmallest(5).items()},
                         "scaled_worst_years": {int(k): float(v) for k, v in yr_s.nsmallest(5).items()},
                         "year_2009": {"raw": float(yr_raw[2009]), "scaled": float(yr_s[2009])}}

    # ---- M8 stats + cost sensitivity (scaled sleeve, excess of T-bills)
    out["M8_performance"] = {"1927-2026": stats(s0), "1963-2026": stats(s0.loc["1963":]), "2000-2026": stats(s0.loc["2000":]),
                             "2015-10..2020": stats(s0.loc["2015-10":"2020"]), "2021-2026": stats(s0.loc["2021":]),
                             "post_publication_1994+": stats(s0.loc["1994":])}
    sens = {}
    for tc_bp in [10, 20, 40]:
        for b in [0.005, 0.02, 0.05]:
            r_, _ = sleeve(wml_d, 2 * 12 * 0.35 * tc_bp * 1e-4, b)
            sens[f"{tc_bp}bp | borrow {b:.1%}"] = {"2000-26": stats(r_.loc["2000":])["cagr"], "2021-26": stats(r_.loc["2021":])["cagr"]}
    out["M8_cost_sensitivity"] = sens

    # ---- M9 margin
    out["M9_margin"] = {"scale_mean": float(sc0.loc["2015-10":].mean()), "scale_max": float(sc0.loc["2015-10":].max()),
                        "pct_days_scale_above_1": float((sc0.loc["2015-10":] > 1).mean()),
                        "gross_exposure_mean_x_sleeve": float(2 * sc0.loc["2015-10":].mean()),
                        "margin_model_allowance_x_sleeve": 2 * 0.15, "margin_actual_mean_x_sleeve": float(2 * sc0.loc["2015-10":].mean() * 0.15)}
    out["data_end"] = str(d.index[-1].date())
    (OUT / "MOM_validation.json").write_text(json.dumps(out, indent=1, default=float))
    print(json.dumps(out, indent=1, default=float))


if __name__ == "__main__":
    main()
