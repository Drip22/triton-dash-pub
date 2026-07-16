"""Pricing waterfall calculator — codifies the playbook bid stack.

sub quote -> + insurance allocation (1-2%) -> + Unison/FedBid fee (if the
marketplace applies, ~3%) -> + Triton margin (15-25%) -> bid price.
Multiplicative stack, matching the Practice Bid Workflow example
(sub * 1.015 * 1.20).
"""
from __future__ import annotations


def calc_waterfall(
    sub_quote: float,
    insurance_pct: float = 1.5,
    unison_fee_pct: float = 0.0,
    margin_pct: float = 20.0,
    opportunity_text: str = "",
) -> dict:
    """Return line-by-line waterfall + bid price + warnings."""
    lines = []
    running = float(sub_quote)
    lines.append({"label": "Sub quote", "pct": None, "delta": running, "running": round(running, 2)})

    insurance_amt = running * insurance_pct / 100.0
    running += insurance_amt
    lines.append({
        "label": f"Insurance allocation ({insurance_pct}%)",
        "pct": insurance_pct, "delta": round(insurance_amt, 2), "running": round(running, 2),
    })

    unison_amt = running * unison_fee_pct / 100.0
    running += unison_amt
    lines.append({
        "label": f"Unison/FedBid fee ({unison_fee_pct}%)",
        "pct": unison_fee_pct, "delta": round(unison_amt, 2), "running": round(running, 2),
    })

    margin_amt = running * margin_pct / 100.0
    running += margin_amt
    lines.append({
        "label": f"Triton margin ({margin_pct}%)",
        "pct": margin_pct, "delta": round(margin_amt, 2), "running": round(running, 2),
    })

    bid_price = round(running, 2)

    warnings: list[str] = []
    if margin_pct > 25:
        warnings.append(
            f"Margin {margin_pct}% is above the typical broker band (15-25%) — "
            "price realism risk on a competed RFQ."
        )
    text = (opportunity_text or "").lower()
    if unison_fee_pct == 0 and ("unison" in text or "fedbid" in text):
        warnings.append(
            "Opportunity mentions Unison/FedBid but no marketplace fee is "
            "included — Unison adds ~3%; bake it in."
        )

    return {
        "inputs": {
            "sub_quote": sub_quote,
            "insurance_pct": insurance_pct,
            "unison_fee_pct": unison_fee_pct,
            "margin_pct": margin_pct,
        },
        "waterfall": lines,
        "bid_price": bid_price,
        "gross_margin": round(bid_price - sub_quote, 2),
        "warnings": warnings,
    }
