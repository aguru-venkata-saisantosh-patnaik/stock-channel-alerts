"""Fundamental-check prompt to paste into an AI assistant that has web search turned on."""

from .markets import market_of

TEMPLATE = """Please research {name} ({ticker}) as a possible long-term investment, using current sources from the web.

Context: the stock has dropped far below its own 10-year price trend, and I handle the timing of the entry myself. I only need your help with the business side, specifically these two questions:

1. Temporary or lasting? Explain why the share price has fallen. Is the cause something the company can recover from (market panic, a weak quarter, sector rotation, a fixable problem) or does it point to permanent damage to the business (lost competitive position, broken business model, structural decline)?

2. Can it survive? Judge how financially strong the company is: debt and when it falls due, cash and liquidity, free cash flow, interest coverage, and anything that could hurt existing shareholders even without bankruptcy (big share dilution, a dividend cut forced by debt, covenant problems). Use the measures that fit the industry. For banks and insurers, for example, look at capital ratios, liquidity and asset quality. Rate the bankruptcy risk as Low, Moderate, High or Unclear, and explain why.

How to research: start from the most recent annual report and quarterly filing (on the investor-relations site or the official filing site: SEC EDGAR for US companies, NSE or BSE announcements for Indian ones), the latest earnings release, and reliable news about the decline. Treat what management says as claims to check, not as facts.

How to answer: write for a beginner, briefly explaining any jargon, in about 500-800 words. List your sources at the end. Leave out chart or technical analysis.

End with exactly one verdict and two or three sentences explaining it:
- PASSES both checks
- FAILS one or both checks
- NOT ENOUGH EVIDENCE to decide
"""

CRYPTO_TEMPLATE = """Please research {name} ({ticker}) as a possible long-term holding, using current sources from the web.

Context: the price has dropped far below its own long-term trend, and I handle the timing of the entry myself. It is not a company, so there are no earnings or bankruptcy risk to check. I only need your help with these two questions:

1. Temporary or lasting? Explain why the price has fallen. Is it market-wide (interest rates, forced selling, sentiment) or something specific and lasting (regulation, a security flaw, loss of adoption)?

2. Is the network still healthy? Look at security (hash rate or staking), activity, who holds it (including funds and large holders), and legal risks in India and the US. Rate the risk of a permanent loss as Low, Moderate, High or Unclear, and explain why.

How to research: prefer primary data and reliable news, and treat price predictions as opinion, not evidence.

How to answer: write for a beginner, briefly explaining any jargon, in about 500-800 words. List your sources at the end. Leave out chart or technical analysis.

End with exactly one verdict and two or three sentences explaining it:
- PASSES both checks
- FAILS one or both checks
- NOT ENOUGH EVIDENCE to decide
"""


def build(name: str, ticker: str) -> str:
    template = CRYPTO_TEMPLATE if market_of(ticker) == "CRYPTO" else TEMPLATE
    return template.format(name=name, ticker=ticker)
