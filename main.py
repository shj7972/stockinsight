from fastapi import FastAPI, Request, Form
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Template
from starlette.templating import Jinja2Templates
import utils
import og_generator
import pandas as pd
from fastapi.responses import HTMLResponse, PlainTextResponse, Response, StreamingResponse
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import plotly
import plotly.utils
import json
import io
import urllib.parse
from PIL import Image, ImageDraw, ImageFont
from datetime import datetime
import time

import os
import logging
import warnings
import yfinance as yf

# Suppress warnings
yf_logger = logging.getLogger('yfinance')
yf_logger.disabled = True
warnings.filterwarnings("ignore", category=UserWarning, module="praw")

# Set base directory
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = FastAPI(title="Stock Insight AI")

# HEAD 요청 허용 — Googlebot은 리디렉션/크롤링 검증 시 HEAD를 사용함.
# uvicorn/FastAPI는 GET 전용 라우트에 HEAD를 자동 허용하지 않아 405를 반환하고,
# 그 결과 Search Console에서 '리디렉션 오류'로 색인 실패가 반복됨 (2026-09-07 확인).
# ASGI 레벨에서 처리: HEAD → GET으로 바꿔 실행하고, 응답 바디는 비우되
# content-length 헤더는 실제 GET 응답 길이를 그대로 유지(HTTP HEAD 표준).
class HeadToGetMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "HEAD":
            async def send_wrapper(message):
                if message["type"] == "http.response.body":
                    message = {**message, "body": b"", "more_body": message.get("more_body", False)}
                await send(message)
            scope = {**scope, "method": "GET"}
            await self.app(scope, receive, send_wrapper)
        else:
            await self.app(scope, receive, send)

app.add_middleware(HeadToGetMiddleware)

# Static files and templates with absolute paths
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))
templates.env.globals['get_random_banners'] = utils.get_random_banners

import news_manager
import stock_discovery_manager

@app.on_event("startup")
async def startup_event():
    # News updates are handled by an external script to prevent worker conflicts.
    # Kick off background pre-warm so popular tickers respond instantly.
    import threading
    t = threading.Thread(target=_prewarm_task, daemon=True, name="prewarm")
    t.start()


# Major Indices
MAJOR_INDICES = {
    "미국": [
        ("^GSPC", "S&P 500"),
        ("^IXIC", "NASDAQ"),
        ("^DJI", "Dow Jones")
    ],
    "한국": [
        ("^KS11", "KOSPI"),
        ("^KQ11", "KOSDAQ")
    ]
}

import time

# Candidate Stocks for Dynamic Ranking (Top ~30 by Cap/Interest)
US_CANDIDATES = [
    ("AAPL", "Apple"), ("MSFT", "Microsoft"), ("GOOGL", "Alphabet"), ("AMZN", "Amazon"),
    ("NVDA", "Nvidia"), ("TSLA", "Tesla"), ("META", "Meta"), ("AMD", "AMD"),
    ("NFLX", "Netflix"), ("INTC", "Intel"), ("PLTR", "Palantir"), ("COIN", "Coinbase"),
    ("GME", "GameStop"), ("AMC", "AMC"), ("DIS", "Disney"), ("PYPL", "PayPal"),
    ("SQ", "Block"), ("SHOP", "Shopify"), ("UBER", "Uber"), ("ABNB", "Airbnb"),
    ("JPM", "JPMorgan"), ("V", "Visa"), ("JNJ", "J&J"), ("WMT", "Walmart"),
    ("PG", "P&G"), ("XOM", "Exxon"), ("CVX", "Chevron"), ("KO", "Coca-Cola"),
    ("PEP", "PepsiCo"), ("COST", "Costco")
]

KR_CANDIDATES = [
    ("005930.KS", "삼성전자"), ("000660.KS", "SK하이닉스"), ("035420.KS", "NAVER"),
    ("035720.KS", "카카오"), ("005380.KS", "현대차"), ("000270.KS", "기아"),
    ("051910.KS", "LG화학"), ("373220.KS", "LG에너지솔루션"), ("207940.KS", "삼성바이오"),
    ("006400.KS", "삼성SDI"), ("068270.KS", "셀트리온"), ("005490.KS", "POSCO홀딩스"),
    ("028260.KS", "삼성물산"), ("105560.KS", "KB금융"), ("055550.KS", "신한지주"),
    ("086790.KS", "하나금융지주"), ("015760.KS", "한국전력"), ("032830.KS", "삼성생명"),
    ("034020.KS", "두산에너빌리티"), ("012330.KS", "현대모비스"), ("247540.KQ", "에코프로비엠"),
    ("091990.KQ", "셀트리온헬스케어"), ("066970.KQ", "엘앤에프"), ("028300.KQ", "HLB"),
    ("403870.KQ", "HPSP"), ("293490.KQ", "카카오게임즈"), ("035900.KQ", "JYP Ent."),
    ("122870.KQ", "와이지엔터"), ("352820.KQ", "하이브"), ("011200.KS", "HMM")
]

# Ranking Cache
_ranking_cache = {
    "us": {"data": [], "ts": 0},
    "kr": {"data": [], "ts": 0}
}
CACHE_DURATION = 600  # 10 minutes

# ── Analysis Result Cache ──────────────────────────────────────────────────────
# Stores full get_analysis_context() output per ticker.
# TTL=900s (15 min) — fresh enough for intraday analysis; eliminates cold-start latency.
_analysis_cache: dict = {}
_ANALYSIS_CACHE_TTL = 900  # 15 minutes


def _get_cached_analysis(ticker: str) -> dict | None:
    entry = _analysis_cache.get(ticker.upper())
    if entry and time.time() - entry["ts"] < _ANALYSIS_CACHE_TTL:
        return entry["data"]
    return None


def _set_cached_analysis(ticker: str, data: dict):
    _analysis_cache[ticker.upper()] = {"data": data, "ts": time.time()}


# Pre-warm targets: top 15 US + top 10 KR by market interest
_PREWARM_US = [t for t, _ in [
    ("NVDA", "Nvidia"), ("AAPL", "Apple"), ("MSFT", "Microsoft"),
    ("TSLA", "Tesla"), ("GOOGL", "Alphabet"), ("META", "Meta"),
    ("AMZN", "Amazon"), ("AMD", "AMD"), ("PLTR", "Palantir"),
    ("NFLX", "Netflix"), ("JPM", "JPMorgan"), ("V", "Visa"),
    ("COIN", "Coinbase"), ("SHOP", "Shopify"), ("UBER", "Uber"),
]]
_PREWARM_KR = [t for t, _ in [
    ("005930.KS", "삼성전자"), ("000660.KS", "SK하이닉스"),
    ("035420.KS", "NAVER"), ("035720.KS", "카카오"),
    ("005380.KS", "현대차"), ("000270.KS", "기아"),
    ("247540.KQ", "에코프로비엠"), ("068270.KS", "셀트리온"),
    ("373220.KS", "LG에너지솔루션"), ("207940.KS", "삼성바이오"),
]]


def _prewarm_task():
    """Background thread: pre-populate analysis cache for popular tickers."""
    import threading
    logger = logging.getLogger("prewarm")
    logger.info("[pre-warm] starting analysis cache warm-up")

    targets = _PREWARM_US + _PREWARM_KR
    for ticker in targets:
        # Skip if already cached (e.g. another worker beat us to it)
        if _get_cached_analysis(ticker) is not None:
            continue
        try:
            data = get_analysis_context(ticker)
            if data:
                logger.info(f"[pre-warm] cached {ticker}")
        except Exception as e:
            logger.warning(f"[pre-warm] failed {ticker}: {e}")
        # Short sleep to avoid hammering yfinance rate limits
        time.sleep(2)

    logger.info("[pre-warm] warm-up complete")

def get_popular_tickers(candidates, region_key, top_n=10):
    """
    Get Top N tickers sorted by today's volume.
    Uses caching to avoid frequent API calls.
    """
    import yfinance as yf
    
    today = datetime.now()
    ONE_DAY_MS = 24 * 60 * 60 * 1000
    
    global _ranking_cache
    now = time.time()
    
    # Check cache
    if now - _ranking_cache[region_key]['ts'] < CACHE_DURATION and _ranking_cache[region_key]['data']:
        return _ranking_cache[region_key]['data']
    
    try:
        # Fetch data in batch
        tickers_list = [t[0] for t in candidates]
        tickers_str = " ".join(tickers_list)
        
        # Download volume only
        data = yf.download(tickers_str, period="1d", progress=False, auto_adjust=True)
        
        if data.empty:
            # Fallback to simple first 10 if data fails
            return candidates[:top_n]
            
        # Handle MultiIndex columns if present (common in recent yfinance)
        # We need "Volume" column.
        # structure might be: Volume -> Ticker A, Ticker B...
        
        if 'Volume' in data:
            vol_data = data['Volume'].iloc[-1] # Series of Tickers
            
            # Sort by volume desc
            sorted_vol = vol_data.sort_values(ascending=False)
            
            # Reconstruct list of (ticker, name)
            # Map ticker to name efficiently
            name_map = {t[0]: t[1] for t in candidates}
            
            top_tickers = []
            for ticker in sorted_vol.index:
                if ticker in name_map:
                    top_tickers.append((ticker, name_map[ticker]))
                if len(top_tickers) >= top_n:
                    break
                    
            # Update cache
            _ranking_cache[region_key] = {
                "data": top_tickers,
                "ts": now
            }
            return top_tickers
            
        else:
            return candidates[:top_n]
            
    except Exception as e:
        print(f"Ranking Error ({region_key}): {e}")
        # Return previous cache or default fallback
        if _ranking_cache[region_key]['data']:
            return _ranking_cache[region_key]['data']
        return candidates[:top_n]

# Placeholders for initial render (will be dynamic)
US_TOP_TICKERS = US_CANDIDATES[:10]
KR_TOP_TICKERS = KR_CANDIDATES[:10]

def create_chart(history, metrics_df):
    """Create Plotly chart and return as dict"""
    # Convert index to string for JSON serialization
    dates = [str(d) for d in history.index]
    
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, 
                        vertical_spacing=0.03, subplot_titles=('Price & SMA', 'Volume'), 
                        row_heights=[0.7, 0.3])
    
    # Candlestick
    fig.add_trace(go.Candlestick(
        x=dates,
        open=history['Open'].tolist(),
        high=history['High'].tolist(),
        low=history['Low'].tolist(),
        close=history['Close'].tolist(),
        name='Price',
        increasing_line_color='#10b981',
        decreasing_line_color='#ef4444'
    ), row=1, col=1)
    
    # SMAs
    fig.add_trace(go.Scatter(
        x=dates,
        y=metrics_df['sma_20'].tolist(),
        line=dict(color='#38bdf8', width=1.5),
        name='SMA 20'
    ), row=1, col=1)
    
    fig.add_trace(go.Scatter(
        x=dates,
        y=metrics_df['sma_50'].tolist(),
        line=dict(color='#818cf8', width=1.5),
        name='SMA 50'
    ), row=1, col=1)
    
    # Volume
    fig.add_trace(go.Bar(
        x=dates,
        y=history['Volume'].tolist(),
        name='Volume',
        marker_color='#64748b',
        opacity=0.8
    ), row=2, col=1)
    
    fig.update_layout(
        height=650,
        xaxis_rangeslider_visible=False,
        template="plotly_dark",
        plot_bgcolor='rgba(0,0,0,0)',
        paper_bgcolor='rgba(0,0,0,0)',
        font=dict(color='#94a3b8', family='Inter', size=11),
        margin=dict(l=20, r=20, t=40, b=20),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
            bgcolor='rgba(0,0,0,0)'
        ),
        hovermode='x unified'
    )
    
    fig.update_xaxes(showgrid=True, gridwidth=1, gridcolor='rgba(255,255,255,0.05)', zeroline=False)
    fig.update_yaxes(showgrid=True, gridwidth=1, gridcolor='rgba(255,255,255,0.05)', zeroline=False)
    
    # Convert to dict for template
    return fig.to_dict()

def get_analysis_context(ticker: str):
    """Reuseable function to analyze stock data (with 15-min in-memory cache)."""
    if not ticker:
        return None

    ticker = ticker.strip()

    # Return cached result if fresh
    cached = _get_cached_analysis(ticker)
    if cached is not None:
        return cached

    history, info = utils.get_stock_data(ticker)
    if history is None or history.empty:
        return None

    metrics_df = utils.calculate_metrics(history)
    news = utils.get_news(ticker)
    sentiment_score, sentiment_details = utils.analyze_sentiment(news)
    verdict, advice_list = utils.generate_advice(metrics_df, sentiment_score)
    
    # Translate news titles
    translated_news = []
    for item in sentiment_details[:5]:
        translated_title = utils.translate_text(item['title'])
        translated_news.append({
            **item,
            'translated_title': translated_title if translated_title else item['title']
        })
    
    # Create chart
    chart_json = create_chart(history, metrics_df)  # Already returns dict
    
    current_price = history['Close'].iloc[-1]
    prev_price = history['Close'].iloc[-2] if len(history) > 1 else current_price
    delta = current_price - prev_price
    
    # Determine verdict color
    verdict_map = {
        "강력 매수 (Strong Buy) 🚀": "강력 매수 (Strong Buy) 🚀",
        "매수 (Buy) ✅": "매수 (Buy) ✅",
        "보류 (Hold) ✋": "보류 (Hold) ✋",
        "매도 (Sell) ❌": "매도 (Sell) ❌",
        "강력 매도 (Strong Sell) 📉": "강력 매도 (Strong Sell) 📉"
    }
    verdict_text = verdict_map.get(verdict, verdict)
    
    if "매수" in verdict_text or "Buy" in verdict_text:
        verdict_color = "#4CAF50"
        verdict_class = "verdict-buy"
        if "Strong" in verdict_text or "강력" in verdict_text:
             verdict_class = "verdict-strong-buy"
    elif "매도" in verdict_text or "Sell" in verdict_text:
        verdict_color = "#f44336"
        verdict_class = "verdict-sell"
        if "Strong" in verdict_text or "강력" in verdict_text:
             verdict_class = "verdict-strong-sell"
    else:
        verdict_color = "#ff9800"
        verdict_class = "verdict-hold"
    
    result = {
        'ticker': ticker,
        'clean_ticker': ticker.split('.')[0],
        'company_name': info.get('longName', ticker),
        'current_price': current_price,
        'prev_price': prev_price,
        'delta': delta,
        'currency_symbol': "₩" if ticker.endswith(".KS") or ticker.endswith(".KQ") else "$",
        'verdict': verdict_text,
        'verdict_color': verdict_color,
        'verdict_class': verdict_class,
        'chart_json': chart_json,
        'summary': utils.translate_text(info.get('longBusinessSummary', '정보 없음')) if info.get('longBusinessSummary') != '정보 없음' else '정보 없음',
        'market_cap': utils.format_market_cap(info.get('marketCap', 0), ticker),
        'pe_ratio': f"{info['trailingPE']:.2f}" if info.get('trailingPE') else 'N/A',
        'dividend_yield': info.get('dividendYield', 0) if info.get('dividendYield') else None,
        'sentiment_score': sentiment_score,
        'sentiment_details': translated_news,
        'news_count': len(sentiment_details),
        'pbr': f"{info['priceToBook']:.2f}" if info.get('priceToBook') else 'N/A',
        'roe': f"{info['returnOnEquity']*100:.2f}%" if info.get('returnOnEquity') else 'N/A',
        'eps': f"{info['trailingEps']:.2f}" if info.get('trailingEps') else 'N/A',
        'week52_high': utils.format_price_short(info.get('fiftyTwoWeekHigh'), ticker),
        'week52_low': utils.format_price_short(info.get('fiftyTwoWeekLow'), ticker),
        'advice_list': [
            {
                'text': advice,
                'color': "#4CAF50" if ("매수" in advice or "상승" in advice or "긍정" in advice) else
                        "#f44336" if ("매도" in advice or "하락" in advice or "부정" in advice) else
                        "#ff9800"
            }
            for advice in advice_list
        ]
    }

    # Store in cache so subsequent requests are instant (TTL=15 min)
    _set_cached_analysis(ticker, result)
    return result

# ── ML 예측 캐시 (6시간) ──────────────────────────────────────────────────
_main_predictions_cache: dict = {"data": None, "ts": 0}
_PRED_CACHE_SEC = 21600  # 6 hours
_PREDICTIONS_JSON = os.path.join(BASE_DIR, "static", "predictions.json")


def _get_main_index_predictions() -> list:
    """다음 달 지수 방향 예측. 사전 계산된 JSON 파일 우선 로드, 없으면 런타임 계산.

    - Features: fed_rate, cpi_yoy, treasury_10y, usd_krw_yoy, ind_prod_yoy, wti_yoy, vix
    - Label: 1 if index is higher next month, 0 otherwise
    - One model per index, trained on all available historical data
    """
    global _main_predictions_cache
    now = time.time()

    # 사전 계산된 JSON 파일이 있으면 우선 사용 (6시간 캐시)
    if os.path.exists(_PREDICTIONS_JSON):
        try:
            mtime = os.path.getmtime(_PREDICTIONS_JSON)
            if _main_predictions_cache["data"] is not None and now - _main_predictions_cache["ts"] < _PRED_CACHE_SEC:
                return _main_predictions_cache["data"]
            with open(_PREDICTIONS_JSON, 'r', encoding='utf-8') as f:
                data = json.load(f)
            preds = data.get("predictions", [])
            if preds:
                _main_predictions_cache = {"data": preds, "ts": now}
                return preds
        except Exception as e:
            print(f"predictions.json load error: {e}")

    if _main_predictions_cache["data"] is not None and now - _main_predictions_cache["ts"] < _PRED_CACHE_SEC:
        return _main_predictions_cache["data"]

    results = []
    try:
        from sklearn.ensemble import RandomForestClassifier
        from sklearn.preprocessing import StandardScaler
        import yfinance as yf

        csv_path = os.path.join(BASE_DIR, "static", "economic_indicators.csv")
        if not os.path.exists(csv_path):
            return []

        df = pd.read_csv(csv_path)
        df['date'] = pd.to_datetime(df['date'])
        df = df.sort_values('date').reset_index(drop=True)

        # Feature engineering
        rate_cols = ['fed_rate', 'treasury_10y', 'vix']
        trend_cols = ['cpi', 'usd_krw', 'wti', 'ind_prod']
        feat_cols = rate_cols + [f'{c}_yoy' for c in trend_cols]

        for c in rate_cols + trend_cols:
            df[c] = pd.to_numeric(df[c], errors='coerce')
        for c in trend_cols:
            df[f'{c}_yoy'] = df[c].pct_change(periods=12, fill_method=None) * 100

        target_indices = [
            ('^IXIC', 'NASDAQ',  '#38bdf8'),
            ('^GSPC', 'S&P 500', '#818cf8'),
            ('^KS11', 'KOSPI',   '#4ade80'),
        ]

        for ticker_sym, name, color in target_indices:
            try:
                # Download monthly index history
                hist = yf.download(ticker_sym, start='1995-01-01', interval='1mo',
                                   progress=False, auto_adjust=True)
                if hist.empty:
                    continue

                close = hist['Close'].squeeze()
                idx_df = pd.DataFrame({
                    'date': pd.to_datetime(close.index).to_period('M').to_timestamp(),
                    'price': close.values.astype(float)
                }).dropna()
                idx_df['date'] = idx_df['date'].dt.normalize()

                # Merge with economic indicators
                merged = pd.merge(
                    df[['date'] + feat_cols].dropna(subset=feat_cols),
                    idx_df, on='date', how='inner'
                ).sort_values('date').reset_index(drop=True)

                # Label: 1 if next month's price > current
                merged['target'] = (merged['price'].shift(-1) > merged['price']).astype(int)
                # Drop last row (no future label) and any NaN
                merged = merged.iloc[:-1].dropna(subset=feat_cols + ['target'])

                if len(merged) < 60:
                    continue

                # Training on all historical data except the last row (current state)
                # We need to predict for the current (last) feature vector
                econ_latest = df[['date'] + feat_cols].dropna(subset=feat_cols).iloc[[-1]]

                X_train = merged[feat_cols].values
                y_train = merged['target'].values

                sc = StandardScaler()
                X_train_s = sc.fit_transform(X_train)
                X_latest_s = sc.transform(econ_latest[feat_cols].values)

                rf = RandomForestClassifier(
                    n_estimators=200,
                    max_depth=4,           # prevent overfitting with limited data
                    min_samples_leaf=5,
                    random_state=42,
                    class_weight='balanced'
                )
                rf.fit(X_train_s, y_train)

                proba = rf.predict_proba(X_latest_s)[0]  # [p_down, p_up]
                p_up = float(proba[1])

                # Direction and confidence
                if p_up >= 0.5:
                    final_dir = 1
                    confidence = p_up * 100
                else:
                    final_dir = 0
                    confidence = (1 - p_up) * 100

                results.append({
                    'ticker': ticker_sym,
                    'name': name,
                    'color': color,
                    'direction': '상승' if final_dir == 1 else '하락',
                    'direction_icon': '📈' if final_dir == 1 else '📉',
                    'direction_color': '#4ade80' if final_dir == 1 else '#f87171',
                    'confidence': float(round(confidence, 1)),
                    'data_months': len(merged),
                })
            except Exception as e:
                print(f"Prediction Error [{name}]: {e}")
                continue

        _main_predictions_cache = {"data": results, "ts": now}
    except ImportError:
        print("sklearn not available — skipping predictions")
    except Exception as e:
        print(f"Prediction Error: {e}")
    return results



def _render_dashboard(request: Request, ticker: str = ""):
    """Internal: render the dashboard/stock analysis page"""
    # default OG
    og_image = "/static/og-image.png"

    # Dynamic Rankings
    us_tickers = get_popular_tickers(US_CANDIDATES, 'us')
    kr_tickers = get_popular_tickers(KR_CANDIDATES, 'kr')

    # Get major indices data
    indices_data = {}
    for region, indices in MAJOR_INDICES.items():
        indices_data[region] = []
        for tick, name in indices:
            current, change, change_pct = utils.get_index_data(tick)
            if current is not None:
                indices_data[region].append({
                    'name': name,
                    'ticker': tick,
                    'current': current,
                    'change': change,
                    'change_pct': change_pct
                })

    # Get stock data if ticker is provided
    stock_data = None
    news_data = []
    index_predictions = []

    if ticker:
        stock_data = get_analysis_context(ticker)
        if stock_data:
            # Construct dynamic OG URL
            params = {
                "ticker": stock_data['ticker'],
                "price": f"{stock_data['current_price']:,.0f}",
                "change": f"{stock_data['delta']:+,.0f}",
                "pct": f"{(stock_data['delta']/stock_data['prev_price'])*100:+.2f}%",
                "verdict": stock_data['verdict'].split('(')[0].strip() if '(' in stock_data['verdict'] else stock_data['verdict'],
                "color": stock_data['verdict_color']
            }
            query = urllib.parse.urlencode(params)
            og_image = f"/api/og?{query}&v={int(time.time())}"
    else:
        # Load news only if on main page (no ticker)
        news_data = news_manager.get_latest_news()
        # ML predictions for main page (cached)
        try:
            index_predictions = _get_main_index_predictions()
        except Exception:
            index_predictions = []

    # Blog posts for dashboard
    blog_posts = get_blog_posts()[:3] if not ticker else []

    # Reality Gap 요약 (메인 위젯용, 실패해도 페이지는 정상)
    try:
        rg_data = _get_reality_gap_summary()
    except Exception:
        rg_data = None

    return templates.TemplateResponse("index.html", {
        "request": request,
        "indices_data": indices_data,
        "stock_data": stock_data,
        "news_data": news_data,
        "index_predictions": index_predictions,
        "blog_posts": blog_posts,
        "us_tickers": us_tickers,
        "kr_tickers": kr_tickers,
        "reality_gap_data": rg_data,
        "selected_ticker": ticker,
        "og_image": og_image
    })


def _get_reality_gap_summary():
    """메인 대시보드용 Reality Gap 요약 (JSON 캐시 재사용, 실패 시 None)"""
    import json as _json
    try:
        with open(os.path.join(BASE_DIR, "static", "reality_gap.json"), encoding="utf-8") as f:
            return _json.load(f)
    except Exception as e:
        logger.warning(f"reality_gap.json 로드 실패: {e}")
        return None

@app.get("/health", include_in_schema=False)
async def health_check():
    """Lightweight health check for Render; no external API or DB calls."""
    return {"status": "ok"}

@app.get("/", response_class=HTMLResponse)
async def home(request: Request, ticker: str = ""):
    """Main page - redirects to /stock/<ticker> if ticker query param is present"""
    if ticker:
        resolved_ticker = utils.resolve_ticker(ticker.strip())
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url=f"/stock/{resolved_ticker.upper()}", status_code=301)
    return _render_dashboard(request)

@app.post("/", response_class=HTMLResponse)
async def search_stock(request: Request, ticker: str = Form(...)):
    """Handle stock search form submission - redirect to clean URL"""
    resolved_ticker = utils.resolve_ticker(ticker.strip())
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url=f"/stock/{resolved_ticker.upper()}", status_code=302)

@app.get("/api/search-ticker")
async def search_ticker_api(q: str = ""):
    """자동완성용 티커/종목명 검색 API (ticker_db.json 기반 확장 검색)"""
    from fastapi.responses import JSONResponse
    q = q.strip()
    if len(q) < 1:
        return JSONResponse([])

    q_upper = q.upper()

    # Load extended ticker DB (module-level cache)
    db = _load_ticker_db()

    # Priority-tiered matching
    tier1, tier2, tier3 = [], [], []
    for c in db:
        t_up = c["ticker"].upper()
        n_up = c["name"].upper()
        if t_up == q_upper or t_up.startswith(q_upper):
            tier1.append(c)
        elif n_up.startswith(q_upper):
            tier2.append(c)
        elif q_upper in t_up or q_upper in n_up:
            tier3.append(c)

    results = (tier1 + tier2 + tier3)[:8]
    return JSONResponse(results)


# ── Ticker DB cache ────────────────────────────────────────────────────────────
_ticker_db_cache: list = []
_TICKER_DB_PATH = os.path.join(BASE_DIR, "static", "ticker_db.json")


def _load_ticker_db() -> list:
    global _ticker_db_cache
    if _ticker_db_cache:
        return _ticker_db_cache
    try:
        with open(_TICKER_DB_PATH, "r", encoding="utf-8") as f:
            _ticker_db_cache = json.load(f)
    except Exception as e:
        print(f"[ticker_db] load error: {e}")
        # Fallback to hardcoded candidates
        _ticker_db_cache = [
            {"ticker": t, "name": n, "region": "🇺🇸"} for t, n in US_CANDIDATES
        ] + [
            {"ticker": t, "name": n, "region": "🇰🇷"} for t, n in KR_CANDIDATES
        ]
    return _ticker_db_cache

@app.get("/stock/{ticker}", response_class=HTMLResponse)
async def stock_detail(request: Request, ticker: str):
    """Stock analysis with clean URL"""
    resolved_ticker = utils.resolve_ticker(ticker.strip())
    if resolved_ticker.upper() != ticker.upper():
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url=f"/stock/{resolved_ticker.upper()}", status_code=301)
    return _render_dashboard(request, ticker=resolved_ticker.upper())

@app.get("/api/og")
async def get_og_image(
    ticker: str = "",
    price: str = "",
    change: str = "",
    pct: str = "",
    verdict: str = "",
    color: str = ""
):
    """Generate dynamic OG image for stocks"""
    if not ticker:
        # Fallback to static og image
        with open(os.path.join(BASE_DIR, "static", "og-image.png"), "rb") as f:
            return StreamingResponse(io.BytesIO(f.read()), media_type="image/png")
    
    # Fetch name (we can optimize by using the cached data or passing name in URL)
    # But since it's just an OG image, it's mostly fetched by crawler once
    name = ticker
    try:
        import yfinance as yf
        # Check cache or simple fetch (we will just use ticker name instead of full name to save time if needed)
        info = yf.Ticker(ticker).info
        name = info.get('shortName', info.get('longName', ticker))
    except Exception:
        pass
        
    trend = "up" if "+" in change else "down" if "-" in change else "neutral"

    img_byte_arr = og_generator.generate_stock_og_image(
        ticker=ticker,
        name=name,
        current_price=price,
        change_pct=pct,
        trend=trend
    )
    
    return StreamingResponse(img_byte_arr, media_type="image/png")

@app.get("/ads.txt", response_class=PlainTextResponse)
async def ads_txt():
    """Serve ads.txt for Google AdSense"""
    import os
    with open("ads.txt", "r", encoding="utf-8") as f:
        content = f.read()
    return content

@app.get("/tools", response_class=HTMLResponse)
async def tools_hub(request: Request):
    """Tools Hub Page"""
    return templates.TemplateResponse("tools.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr')
    })

@app.get("/yield-calculator", response_class=HTMLResponse)
async def yield_calculator(request: Request):
    """Yield Calculator Page"""
    return templates.TemplateResponse("yield_calc.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr')
    })

@app.get("/per-calculator", response_class=HTMLResponse)
async def per_calculator(request: Request):
    """PER/PBR Calculator Page"""
    return templates.TemplateResponse("per_calc.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr')
    })

@app.get("/target-price-calculator", response_class=HTMLResponse)
async def target_price_calculator(request: Request):
    """Target Price Calculator Page"""
    return templates.TemplateResponse("target_price.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr')
    })

@app.get("/compound-calculator", response_class=HTMLResponse)
async def compound_calculator(request: Request):
    """Compound Interest Calculator Page"""
    return templates.TemplateResponse("compound_calc.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr')
    })

@app.get("/dividend-calculator", response_class=HTMLResponse)
async def dividend_calculator(request: Request):
    """Dividend Yield Calculator Page"""
    return templates.TemplateResponse("dividend_calc.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr')
    })

@app.get("/bep-calculator", response_class=HTMLResponse)
async def bep_calculator(request: Request):
    """Break-Even Point Calculator Page"""
    return templates.TemplateResponse("bep_calc.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr')
    })

@app.get("/rental-yield-calculator", response_class=HTMLResponse)
async def rental_yield_calculator(request: Request):
    """임대수익률 계산기"""
    return templates.TemplateResponse("rental_yield_calc.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr')
    })

@app.get("/jeonse-calculator", response_class=HTMLResponse)
async def jeonse_calculator(request: Request):
    """전월세 전환율 계산기"""
    return templates.TemplateResponse("jeonse_calc.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr')
    })

@app.get("/mortgage-calculator", response_class=HTMLResponse)
async def mortgage_calculator(request: Request):
    """대출 상환 계산기"""
    return templates.TemplateResponse("mortgage_calc.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr')
    })

@app.get("/realestate-vs-stock", response_class=HTMLResponse)
async def realestate_vs_stock(request: Request):
    """부동산 vs 주식 비교 계산기"""
    return templates.TemplateResponse("realestate_vs_stock.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr')
    })


@app.get("/fear-greed-index", response_class=HTMLResponse)
async def fear_greed_index(request: Request):
    """Fear & Greed Index Page"""
    import yfinance as yf
    import pandas as pd
    import numpy as np
    import plotly.graph_objects as go
    import json
    
    error = None
    final_score = 0
    details = {}
    gauge_json = None
    trend_json = None
    
    try:
        # Fetch Data (2y for SMA125 buffer, 1y for trend display)
        sp500 = yf.Ticker("^GSPC")
        vix = yf.Ticker("^VIX")
        
        # Fetch history
        sp500_hist = sp500.history(period="2y") 
        vix_hist = vix.history(period="1y") # We only need 1y of VIX as it doesn't need long moving avg
        
        if sp500_hist.empty or vix_hist.empty:
            raise Exception("시장 데이터를 불러오는데 실패했습니다.")
            
        # Normalize Index (Remove Timezone) to ensure alignment
        sp500_hist.index = pd.to_datetime(sp500_hist.index).tz_localize(None)
        vix_hist.index = pd.to_datetime(vix_hist.index).tz_localize(None)
            
        # --- Vectorized Calculation ---
        
        # 1. Momentum Series (Close vs 125 SMA)
        sp500_close = sp500_hist['Close']
        sma_125 = sp500_close.rolling(window=125).mean()
        
        # Calculate Momentum %
        # We align indexes safely
        common_idx = sp500_close.index.intersection(vix_hist.index)
        
        # Filter to common dates (last ~1y)
        # Note: SMA125 will have NaN for first 124 days, but since we fetched 2y, 
        # the last 1y of data should have valid SMA.
        
        df = pd.DataFrame(index=common_idx)
        df['SP500_Close'] = sp500_close[common_idx]
        df['SMA_125'] = sma_125[common_idx]
        df['VIX_Close'] = vix_hist['Close'][common_idx]
        
        # Drop any remaining NaNs (e.g. if VIX has gaps or SMA not ready)
        df.dropna(inplace=True)
        
        if df.empty:
            raise Exception("분석을 위한 데이터가 충분하지 않습니다.")
        
        # Momentum Score
        # Logic: (Price - SMA) / SMA. Target 10% deviation? 0.2 scaling
        df['Momentum_Pct'] = (df['SP500_Close'] - df['SMA_125']) / df['SMA_125']
        # Map: -0.1 -> 0, +0.1 -> 100.
        # Formula: ((pct + 0.1) / 0.2) * 100
        df['Mom_Score'] = ((df['Momentum_Pct'] + 0.1) / 0.2 * 100).clip(0, 100)
        
        # 2. Volatility Score (VIX)
        # Logic: 12 (Low Fear) -> 100 score, 35 (High Fear) -> 0 score
        # Note: Fear/Greed index usually: Low VIX = Greed (High Score), High VIX = Fear (Low Score)
        # My formula: 100 - (Vix-12)/(35-12)*100
        df['Vix_Score'] = (100 - (df['VIX_Close'] - 12) / (35 - 12) * 100).clip(0, 100)
        
        # 3. Strength Score (RSI 14)
        # Need to calc RSI on the full SP500 series first then slice
        delta = sp500_close.diff()
        gain = (delta.where(delta > 0, 0)).ewm(alpha=1/14, adjust=False).mean()
        loss = (-delta.where(delta < 0, 0)).ewm(alpha=1/14, adjust=False).mean()
        rs = gain / loss
        rsi_series = 100 - (100 / (1 + rs))
        
        df['RSI'] = rsi_series[df.index]
        
        # RSI Score: 30 -> 0, 70 -> 100
        df['RSI_Score'] = ((df['RSI'] - 30) / (70 - 30) * 100).clip(0, 100)
        
        # Final Score Daily Series
        df['Final_Score'] = (df['Mom_Score'] * 0.4 + df['Vix_Score'] * 0.4 + df['RSI_Score'] * 0.2).fillna(50).astype(int)
        
        # Current Values for Cards
        if df.empty:
             raise Exception("계산 후 데이터가 비어있습니다.")
             
        latest = df.iloc[-1]
        final_score = int(latest['Final_Score'])
        
        details = {
            "Momentum Score": int(latest['Mom_Score']),
            "Volatility Score": int(latest['Vix_Score']),
            "Strength Score": int(latest['RSI_Score']),
            "VIX": round(latest['VIX_Close'], 2),
            "RSI": round(latest['RSI'], 2)
        }
        
        # --- Gauge (Current) ---
        if final_score < 25:
            label = "Extreme Fear"
            color = "#ef4444"
        elif final_score < 45:
            label = "Fear"
            color = "#f97316"
        elif final_score < 55:
            label = "Neutral"
            color = "#eab308"
        elif final_score < 75:
            label = "Greed"
            color = "#84cc16"
        else:
            label = "Extreme Greed"
            color = "#22c55e"
            
        fig_gauge = go.Figure(go.Indicator(
            mode = "gauge+number",
            value = final_score,
            domain = {'x': [0, 1], 'y': [0, 1]},
            title = {'text': label, 'font': {'size': 24, 'color': color}},
            gauge = {
                'axis': {'range': [None, 100], 'tickwidth': 1, 'tickcolor': "white"},
                'bar': {'color': color},
                'bgcolor': "rgba(0,0,0,0)",
                'borderwidth': 2,
                'bordercolor': "gray",
                'steps': [
                    {'range': [0, 25], 'color': 'rgba(239, 68, 68, 0.3)'},
                    {'range': [25, 45], 'color': 'rgba(249, 115, 22, 0.3)'},
                    {'range': [45, 55], 'color': 'rgba(234, 179, 8, 0.3)'},
                    {'range': [55, 75], 'color': 'rgba(132, 204, 22, 0.3)'},
                    {'range': [75, 100], 'color': 'rgba(34, 197, 94, 0.3)'}],
                'threshold': {
                    'line': {'color': "white", 'width': 4},
                    'thickness': 0.75,
                    'value': final_score}
            }
        ))
        
        fig_gauge.update_layout(
            paper_bgcolor = "rgba(0,0,0,0)",
            font = {'color': "white", 'family': "Inter"},
            height = 300,
            margin = dict(l=30, r=30, t=50, b=30)
        )
        gauge_json = fig_gauge.to_json()
        
        # --- Trend Chart (History) ---
        # Plotly Line Chart for df['Final_Score']
        fig_trend = go.Figure()
        
        # Add Line
        fig_trend.add_trace(go.Scatter(
            x=df.index, 
            y=df['Final_Score'],
            mode='lines',
            name='Fear & Greed',
            line=dict(color='#38bdf8', width=2)
        ))
        
        # Add colored background bands (optional, but nice)
        # Or simply update layout
        fig_trend.update_layout(
            title={'text': "최근 1년 변동 추이", 'font': {'size': 18, 'color': 'white'}},
            xaxis=dict(showgrid=False, zeroline=False, tickfont=dict(color='#94a3b8')),
            yaxis=dict(
                range=[0, 100], 
                tickfont=dict(color='#94a3b8'),
                gridcolor='rgba(255,255,255,0.1)'
            ),
            paper_bgcolor='rgba(0,0,0,0)',
            plot_bgcolor='rgba(0,0,0,0)',
            margin=dict(l=40, r=20, t=40, b=40),
            height=300,
            showlegend=False
        )
        
        # Add horizontal zones
        fig_trend.add_hrect(y0=0, y1=25, fillcolor="red", opacity=0.1, layer="below", line_width=0)
        fig_trend.add_hrect(y0=75, y1=100, fillcolor="green", opacity=0.1, layer="below", line_width=0)
        
        trend_json = fig_trend.to_json()
        
    except Exception as e:
        error = str(e)
        import traceback
        traceback.print_exc()
        
    return templates.TemplateResponse("fear_greed.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
        "score": final_score,
        "details": details,
        "gauge_json": gauge_json,
        "trend_json": trend_json,
        "error": error
    })

@app.get("/exchange-rate", response_class=HTMLResponse)
async def exchange_rate(request: Request):
    """Exchange Rate Page with Smart Advice"""
    import yfinance as yf
    import pandas as pd
    import numpy as np
    
    # Fallback rates
    rates = {
        "USD": 1.0, 
        "KRW": 1300.0, 
        "JPY": 145.0, 
        "EUR": 0.9,
        "GBP": 0.8,
        "CNY": 7.2,
        "AUD": 1.5,
        "CAD": 1.35
    }
    analysis = {}
    error = None
    
    try:
        # 1. Fetch Spot Rates (as before)
        # Using separate calls for reliability in this specific template context
        r_krw = yf.Ticker("KRW=X").history(period="1d")['Close'].iloc[-1]
        r_jpy = yf.Ticker("JPY=X").history(period="1d")['Close'].iloc[-1]
        r_cny = yf.Ticker("CNY=X").history(period="1d")['Close'].iloc[-1]
        r_cad = yf.Ticker("CAD=X").history(period="1d")['Close'].iloc[-1]
        
        r_eur_usd = yf.Ticker("EURUSD=X").history(period="1d")['Close'].iloc[-1]
        r_gbp_usd = yf.Ticker("GBPUSD=X").history(period="1d")['Close'].iloc[-1]
        r_aud_usd = yf.Ticker("AUDUSD=X").history(period="1d")['Close'].iloc[-1]
        
        rates = {
            "USD": 1.0,
            "KRW": float(r_krw),
            "JPY": float(r_jpy),
            "EUR": 1.0 / float(r_eur_usd),
            "GBP": 1.0 / float(r_gbp_usd),
            "CNY": float(r_cny),
            "AUD": 1.0 / float(r_aud_usd),
            "CAD": float(r_cad)
        }
        
        # 2. Fetch History for Analysis (USD/KRW and JPY/KRW)
        # Fetch 1 month history
        hist_krw = yf.Ticker("KRW=X").history(period="1mo")['Close']
        hist_jpy = yf.Ticker("JPY=X").history(period="1mo")['Close']
        
        if not hist_krw.empty and not hist_jpy.empty:
            # Align dates
            df = pd.DataFrame({'KRW': hist_krw, 'JPY': hist_jpy}).dropna()
            
            # USD/KRW Analysis
            usd_current = df['KRW'].iloc[-1]
            usd_avg = df['KRW'].mean()
            usd_min = df['KRW'].min()
            usd_max = df['KRW'].max()
            
            usd_status = "보통"
            usd_msg = "평균적인 수준입니다."
            if usd_current < usd_avg * 0.98:
                usd_status = "강력 매수 (환전 추천)"
                usd_msg = "최근 평균보다 매우 낮습니다. 지금 환전하는 것이 유리합니다."
            elif usd_current < usd_avg:
                usd_status = "매수 우위"
                usd_msg = "평균보다 약간 낮습니다. 나쁘지 않은 시기입니다."
            elif usd_current > usd_avg * 1.02:
                usd_status = "관망 (환전 비추천)"
                usd_msg = "최근 평균보다 높습니다. 급하지 않다면 기다려보세요."
            else:
                usd_status = "중립"
                usd_msg = "평균 수준입니다. 분할 환전을 고려하세요."
                
            analysis['USD'] = {
                'current': round(usd_current, 2),
                'avg': round(usd_avg, 2),
                'min': round(usd_min, 2),
                'max': round(usd_max, 2),
                'status': usd_status,
                'message': usd_msg
            }
            
            # JPY/KRW (100 Yen) Analysis
            # 100 JPY = (KRW/USD) / (JPY/USD) * 100
            df['JPYKRW'] = (df['KRW'] / df['JPY']) * 100
            
            jpy_current = df['JPYKRW'].iloc[-1]
            jpy_avg = df['JPYKRW'].mean()
            jpy_min = df['JPYKRW'].min()
            jpy_max = df['JPYKRW'].max()
            
            jpy_status = "보통"
            jpy_msg = "평균적인 수준입니다."
            if jpy_current < jpy_avg * 0.98:
                jpy_status = "강력 매수 (엔화 저렴)"
                jpy_msg = "엔화가 매우 저렴합니다. 여행이나 투자를 위해 환전하기 좋습니다."
            elif jpy_current < jpy_avg:
                jpy_status = "매수 우위"
                jpy_msg = "평균보다 낮습니다. 괜찮은 가격대입니다."
            elif jpy_current > jpy_avg * 1.02:
                jpy_status = "관망 (엔화 비쌈)"
                jpy_msg = "엔화가 다소 비쌉니다. 추이를 지켜보세요."
            
            analysis['JPY'] = {
                'current': round(jpy_current, 2),
                'avg': round(jpy_avg, 2),
                'min': round(jpy_min, 2),
                'max': round(jpy_max, 2),
                'status': jpy_status,
                'message': jpy_msg
            }
        
    except Exception as e:
        error = f"데이터를 가져오는데 실패했습니다: {str(e)}"
        print(f"Exchange Analysis Error: {e}")
        
    return templates.TemplateResponse("exchange.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
        "rates": rates,
        "analysis": analysis,
        "error": error
    })

@app.get("/etf-explorer", response_class=HTMLResponse)
async def etf_explorer(request: Request, ticker: str = ""):
    """ETF Explorer Page"""
    categories = [
        {
            "id": "korea",
            "icon": "🇰🇷",
            "title": "대한민국 인기 ETF",
            "desc": "세계 시장에서 주목받는 한국의 대표 우량주와 핵심 성장 테마(반도체, 2차전지 등)에 투자하세요.",
            "theme": "korea",
            "etf_list": [
                ("069500.KS", "KODEX 200", "코스피 200 지수 추종 (대한민국 대표)"),
                ("229200.KS", "KODEX 코스닥150", "코스닥 150 지수 추종 (국내 인기 상위)"),
                ("459580.KS", "KODEX CD금리액티브", "금리형 ETF (파킹통장 대체형 인기 1위)"),
                ("381170.KS", "TIGER 미국테크TOP10", "미국 빅테크 우량주 10개 집중 투자"),
                ("465320.KS", "TIGER 미국테크TOP10+10%프리미엄", "빅테크 투자 + 월배당 커버드콜 전략"),
                ("371460.KS", "TIGER 차이나전기차", "중국 전기차/배터리 밸류체인 테마")
            ]
        },
        {
            "id": "us",
            "icon": "🇺🇸",
            "title": "미국 지수 추종",
            "desc": "전 세계 자본이 모이는 미국 시장의 성장성에 투자하는 가장 확실한 방법입니다.",
            "theme": "us",
            "etf_list": [
                ("SPY", "S&P 500 Trust", "미국 대형주 500개 기업 투자 (시장 수익률의 표준)"),
                ("QQQ", "Invesco QQQ", "나스닥 100 기술주 중심 (고성장 테크기업)"),
                ("DIA", "Dow Jones ETF", "다우존스 30개 초우량 전통 기업"),
                ("IWM", "Russell 2000", "미국 중소형주 2000개 (경기 회복기 수혜)"),
                ("VTI", "Vanguard Total Stock", "미국 전체 상장 기업에 분산 투자")
            ]
        },
        {
            "id": "dividend",
            "icon": "💰",
            "title": "배당 & 인컴",
            "desc": "매달 혹은 매분기 들어오는 현금 흐름을 중시하는 안정적인 투자자를 위한 선택입니다.",
            "theme": "dividend",
            "etf_list": [
                ("SCHD", "US Dividend Equity", "10년 연속 배당금을 늘려온 우량 배당 성장주"),
                ("JEPI", "JPMorgan Premium", "주식+콜옵션 매도로 높은 월배당 수익 추구"),
                ("O", "Realty Income", "미국 상업용 부동산 월배당 리츠의 대명사"),
                ("VNQ", "Vanguard Real Estate", "미국 부동산 리츠 시장 전체에 투자"),
                ("DGRO", "Dividend Growth", "지속적으로 배당을 성장시키는 기업에 투자")
            ]
        },
        {
            "id": "tech",
            "icon": "🚀",
            "title": "테크 & 혁신",
            "desc": "미래를 바꿀 혁신 기술(AI, 반도체, 로봇 등)에 투자하여 초과 수익을 노려보세요.",
            "theme": "tech",
            "etf_list": [
                ("SOXX", "Semiconductor ETF", "엔비디아, 브로드컴 등 글로벌 반도체 대표 지수"),
                ("XLK", "Technology Select", "마이크로소프트, 애플 등 S&P 500 기술주"),
                ("ARKK", "ARK Innovation", "파괴적 혁신 기업에 집중 투자 (고변동성)"),
                ("NVDL", "GraniteShares 2x NVDA", "엔비디아 일일 수익률의 2배 추종 (초고위험)"),
                ("CIBR", "First Trust Cyber Security", "전 세계 사이버 보안 선두 기업들")
            ]
        },
        {
            "id": "safe",
            "icon": "🛡️",
            "title": "채권 & 안전자산",
            "desc": "경제 불확실성에 대비하여 포트폴리오의 변동성을 낮춰주는 든든한 방패입니다.",
            "theme": "safe",
            "etf_list": [
                ("TLT", "Lt. Treasury Bond", "20년 이상 미국 장기 국채 (금리 인하 시 수혜)"),
                ("SHY", "1-3 Year Treasury", "미국 단기 국채 (현금과 유사한 안전성)"),
                ("GLD", "SPDR Gold Shares", "금 실물 가격을 추종하는 대표 ETF"),
                ("LQD", "Investment Grade Corp", "우량 등급 미국 회사채 투자"),
                ("IEF", "7-10 Year Treasury", "미국 중기 국채 (가장 표준적인 안전자산)")
            ]
        }
    ]
    
    stock_data = None
    if ticker:
        stock_data = get_analysis_context(ticker)
    
    return templates.TemplateResponse("etf.html", {
        "request": request,
        "selected_ticker": ticker,
        "stock_data": stock_data,
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
        "categories": categories
    })

@app.post("/etf-explorer", response_class=HTMLResponse)
async def etf_explorer_post(request: Request, ticker: str = Form(...)):
    return await etf_explorer(request, ticker)

# ─────────────────────────────────────────────
# 리츠(REITs) 탐험가
# ─────────────────────────────────────────────
REIT_LIST = [
    # (ticker, name, sector_id, sector_label, sector_color, nav_per_share, description)
    ("088980.KS", "맥쿼리인프라",   "infra",    "⚡ 인프라",  "#a855f7", 10500, "유료도로·항만 등 핵심 인프라 자산. 안정적 현금흐름과 높은 배당으로 인컴 투자자 선호"),
    ("395400.KS", "SK리츠",         "office",   "🏙️ 오피스", "#38bdf8", 4800,  "SK 그룹 오피스·주유소 자산 임차. 장기 임대 계약 기반의 안정적 배당"),
    ("432320.KS", "삼성FN리츠",     "office",   "🏙️ 오피스", "#38bdf8", 4500,  "삼성금융사 오피스 임대. 우량 임차인으로 배당 안정성 높음"),
    ("377190.KS", "디앤디플랫폼리츠","mixed",   "🏘️ 복합",   "#4ade80", 3800,  "도심 오피스+리테일 복합 자산. 서울 핵심 입지 포트폴리오"),
    ("451800.KS", "NH프라임리츠",   "office",   "🏙️ 오피스", "#38bdf8", 3500,  "서울 프라임 등급 오피스 빌딩. 기관 투자자 비중 높아 배당 신뢰성 우수"),
    ("350520.KS", "이지스밸류리츠", "office",   "🏙️ 오피스", "#38bdf8", 4000,  "서울 을지로·종로 업무빌딩 중심. 도심권 공실률 낮은 우량 자산"),
    ("334890.KS", "이지스레지던스리츠","mixed",  "🏘️ 복합",   "#4ade80", 2500,  "도심권 주거+상업 복합. 주거 수요 증가에 따른 임대료 상승 수혜 기대"),
    ("348950.KS", "제이알글로벌리츠","office",   "🏙️ 오피스", "#38bdf8", 3200,  "벨기에 파이낸스타워 중심 해외 오피스 투자. 유럽 프라임 오피스 노출"),
    ("432640.KS", "신한알파리츠",   "office",   "🏙️ 오피스", "#38bdf8", 6000,  "서울 판교·강남 IT 업무 빌딩. 테크기업 임차인으로 공실 위험 낮음"),
    ("404990.KS", "미래에셋글로벌리츠","logistics","🚚 물류", "#fbbf24", 3600,  "미국 아마존·DHL 물류센터 임차. 전자상거래 성장에 따른 물류 수요 증가"),
    ("448730.KS", "롯데리츠",       "retail",   "🛒 리테일", "#fb923c", 3300,  "롯데백화점·마트 부동산 임대. 장기 임차를 통한 안정적 현금흐름"),
    ("293940.KS", "케이탑리츠",     "logistics","🚚 물류",  "#fbbf24", 1800,  "수도권 물류센터 중심 포트폴리오. 이커머스 성장으로 물류 자산 가치 상승"),
    ("266940.KS", "이리츠코크렙",   "retail",   "🛒 리테일", "#fb923c", 2200,  "이마트·홈플러스 대형마트 부동산 임대. 필수 소비재 기반 안정 임대료"),
]

def _build_reit_data(ticker_tuple):
    """단일 리츠 데이터 수집 (yfinance)"""
    import yfinance as yf
    ticker, name, sector_id, sector_label, sector_color, nav_per_share, description = ticker_tuple
    try:
        t = yf.Ticker(ticker)
        info = t.info
        hist = t.history(period="1y")

        price = info.get("currentPrice") or info.get("regularMarketPrice") or 0
        prev  = info.get("previousClose") or price
        change_pct = (price - prev) / prev * 100 if prev else 0

        week52_low  = info.get("fiftyTwoWeekLow")  or (hist["Close"].min() if not hist.empty else 0)
        week52_high = info.get("fiftyTwoWeekHigh") or (hist["Close"].max() if not hist.empty else 1)
        week52_pos  = round((price - week52_low) / (week52_high - week52_low) * 100, 1) if week52_high > week52_low else 50

        # 배당수익률 (%)
        div_yield_raw = info.get("dividendYield") or 0
        dividend_yield = round(div_yield_raw * 100, 2) if div_yield_raw > 0 else 0

        # 시가총액 표시
        mktcap = info.get("marketCap") or 0
        if mktcap >= 1_000_000_000_000:
            market_cap = f"{mktcap/1_000_000_000_000:.1f}조"
        elif mktcap >= 100_000_000:
            market_cap = f"{mktcap/100_000_000:.0f}억"
        else:
            market_cap = "—"

        # NAV 대비 할인율 (nav_per_share 기준): (price - nav) / nav * 100
        nav_discount = round((price - nav_per_share) / nav_per_share * 100, 1) if nav_per_share else 0

        return {
            "ticker": ticker,
            "name": name,
            "sector_id": sector_id,
            "sector_label": sector_label,
            "sector_color": sector_color,
            "description": description,
            "price": price,
            "change_pct": round(change_pct, 2),
            "week52_low": week52_low,
            "week52_high": week52_high,
            "week52_pos": week52_pos,
            "dividend_yield": dividend_yield,
            "market_cap": market_cap,
            "nav_discount": nav_discount,
            "nav_per_share": nav_per_share,
        }
    except Exception:
        return None

@app.get("/reit-explorer", response_class=HTMLResponse)
async def reit_explorer(request: Request):
    """리츠(REITs) 탐험가 페이지"""
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime

    reits = []
    error = None

    try:
        with ThreadPoolExecutor(max_workers=6) as ex:
            results = list(ex.map(_build_reit_data, REIT_LIST))
        reits = [r for r in results if r is not None and r["price"] > 0]

        # 기본 정렬: 배당수익률 내림차순
        reits.sort(key=lambda x: x["dividend_yield"], reverse=True)
    except Exception as e:
        error = f"데이터 로드 중 오류가 발생했습니다: {str(e)}"

    # 요약 통계
    valid = [r for r in reits if r["dividend_yield"] > 0]
    avg_dividend = round(sum(r["dividend_yield"] for r in valid) / len(valid), 2) if valid else 0
    max_reit = max(valid, key=lambda x: x["dividend_yield"]) if valid else None
    max_dividend = max_reit["dividend_yield"] if max_reit else 0
    max_dividend_name = max_reit["name"] if max_reit else "—"
    discount_count = sum(1 for r in reits if r["nav_discount"] < 0)

    return templates.TemplateResponse("reit_explorer.html", {
        "request": request,
        "reits": reits,
        "error": error,
        "avg_dividend": avg_dividend,
        "max_dividend": max_dividend,
        "max_dividend_name": max_dividend_name,
        "discount_count": discount_count,
        "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
    })

@app.get("/sector-analysis", response_class=HTMLResponse)
async def sector_analysis(request: Request, cycle: str = "rate_cut"):
    """Sector Analysis Page"""
    import plotly.graph_objects as go
    import json
    
    # 1. Get Recommendations
    recommendation = utils.get_cycle_recommendation(cycle)
    
    # 2. Get Performance Data (Bar Chart)
    perf_data = utils.get_sector_performance()
    
    # 3. Get History Data (Line Chart) [NEW]
    history_data = utils.get_sector_history_data() # Returns dict {sector: [{x,y}...]}
    
    # 4. Get Top Stocks for Bullish Sectors [NEW]
    top_stocks = utils.get_sector_top_stocks(recommendation['bullish'])
    
    # Create Bar Chart Logic (Same as before)
    fig = go.Figure()
    if perf_data:
        tickers = [item['ticker'] for item in perf_data]
        rs_vals = [item['rs_1m'] for item in perf_data]
        colors = ['#4CAF50' if val > 0 else '#f44336' for val in rs_vals]
        
        fig.add_trace(go.Bar(
            x=tickers,
            y=rs_vals,
            marker_color=colors,
            text=[f"{val:+.1f}%" for val in rs_vals],
            textposition='auto'
        ))
        
    fig.update_layout(
        title="최근 1개월 상대 강도 (vs SPY)",
        template="plotly_dark",
        paper_bgcolor='rgba(0,0,0,0)',
        plot_bgcolor='rgba(0,0,0,0)',
        font=dict(color='#94a3b8', family='Inter'),
        margin=dict(l=20, r=20, t=40, b=20),
        xaxis_title="섹터 ETF",
        yaxis_title="상대 수익률 (%)",
    )
    chart_json = fig.to_json()
    
    return templates.TemplateResponse("sector.html", {
        "request": request,
        "current_cycle": cycle,
        "recommendation": recommendation,
        "chart_json": chart_json,
        "trend_json": json.dumps(history_data) if history_data else "{}",
        "top_stocks": top_stocks,
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr')
    })

@app.get("/sentiment-analysis", response_class=HTMLResponse)
async def sentiment_analysis(request: Request):
    """Sentiment Analysis Page"""
    import json
    
    meme_stocks = utils.get_meme_candidates()
    
    # Extract keywords from Meme Stock related text/news [NEW]
    # For now, we simulate by collecting tickers and manual keywords since we don't have deep news db here
    # Ideally, would call utilities.get_news(ticker) for each.
    
    # Simplified Word Cloud Source
    all_titles = []
    # Add dummy/real titles - in real app, fetch news for top meme stocks
    for stock in meme_stocks[:3]:
        # Try to fetch real reddit titles if earlier cache existed, or re-fetch (expensive)
        # For performance, we'll just use ticker + status
        all_titles.append(f"{stock['ticker']} stock analysis value")
        
    # Let's actually use Reddit titles if possible
    # Note: get_meme_candidates calls get_reddit_sentiment internally but doesn't return titles.
    # We might want to optimize this later. For now, we'll run a quick keyword check on Tickers themselves + Metadata
    keywords = utils.get_keywords([s['ticker'] + " Stock Market Analysis" for s in meme_stocks])
    
    # Prepare JSON for Scatter Plot
    meme_json = json.dumps([{
        'ticker': s['ticker'],
        'volatility': s['volatility'],
        'volume_ratio': s['volume_ratio'],
        'change_pct': s['change_pct'],
        'meme_score': s['meme_score']
    } for s in meme_stocks])
    
    return templates.TemplateResponse("sentiment.html", {
        "request": request,
        "meme_stocks": meme_stocks,
        "meme_json": meme_json,
        "keywords": keywords,
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr')
    })

@app.get("/economic-indicators", response_class=HTMLResponse)
async def economic_indicators_page(request: Request):
    """Economic Indicators Dashboard"""
    try:
        import numpy as np
        df = pd.read_csv(os.path.join(BASE_DIR, "static", "economic_indicators.csv"))
        df['date'] = pd.to_datetime(df['date'])
        df = df.sort_values('date').reset_index(drop=True)

        # yfinance로 최신 데이터 보완 (월별 평균 backfill + 실시간 현재가 override)
        try:
            import yfinance as yf
            latest_date = df['date'].max()
            end_dt = datetime.now()

            # 1) 월별 평균 backfill — CSV에 없는 최신 월 행 추가
            yf_map = {
                'smh': 'SMH', 'xli': 'XLI', 'ewy': 'EWY', 'sox': '^SOX',
                'wti': 'CL=F', 'vix': '^VIX', 'treasury_10y': '^TNX', 'usd_krw': 'KRW=X'
            }
            if end_dt > latest_date:
                for col, ticker in yf_map.items():
                    try:
                        hist = yf.download(ticker, start=latest_date.strftime('%Y-%m-%d'),
                                           end=end_dt.strftime('%Y-%m-%d'), interval='1mo', progress=False, auto_adjust=True)
                        if not hist.empty:
                            for idx, row in hist.iterrows():
                                month_start = pd.Timestamp(idx).replace(day=1)
                                if month_start > latest_date:
                                    mask = df['date'] == month_start
                                    if mask.any():
                                        df.loc[mask, col] = float(row['Close'].squeeze() if hasattr(row['Close'], 'squeeze') else row['Close'])
                                    else:
                                        new_row = pd.DataFrame({'date': [month_start], col: [float(row['Close'].squeeze() if hasattr(row['Close'], 'squeeze') else row['Close'])]})
                                        df = pd.concat([df, new_row], ignore_index=True)
                    except Exception as e:
                        # Log error but don't crash the loop
                        print(f"yfinance missing data error for {ticker}: {e}")
                df = df.sort_values('date').reset_index(drop=True)

            # 2) 실시간 현재가 — 오늘 장중/종가로 각 지표의 마지막 값 override
            realtime_map = {
                'wti': 'CL=F', 'vix': '^VIX', 'treasury_10y': '^TNX',
                'usd_krw': 'KRW=X', 'sox': '^SOX',
                'smh': 'SMH', 'xli': 'XLI', 'ewy': 'EWY'
            }
            realtime_values = {}
            rt_tickers = list(realtime_map.values())
            try:
                rt_data = yf.download(rt_tickers, period='2d', interval='1d', progress=False, auto_adjust=True)
                if not rt_data.empty and 'Close' in rt_data.columns:
                    close_df = rt_data['Close'] if hasattr(rt_data['Close'], 'columns') else rt_data[['Close']]
                    for col, ticker in realtime_map.items():
                        if ticker in close_df.columns:
                            series = close_df[ticker].dropna()
                            if not series.empty:
                                realtime_values[col] = float(series.iloc[-1])
            except Exception:
                pass

        except Exception:
            realtime_values = {}


        # 지표 메타 정보
        indicator_meta = {
            'fed_rate':      {'label': 'Fed 기준금리', 'unit': '%',  'icon': '🏦', 'desc': '미국 연방준비제도 기준금리. 높을수록 시장 유동성 감소'},
            'cpi':           {'label': 'CPI (소비자물가)', 'unit': '',  'icon': '🛒', 'desc': '미국 소비자물가지수. 인플레이션 측정 핵심 지표'},
            'treasury_10y':  {'label': '미국 10년 국채', 'unit': '%',  'icon': '📜', 'desc': '10년 만기 미국 국채 수익률. 장기 금리 기대 반영'},
            'usd_krw':       {'label': 'USD/KRW 환율', 'unit': '원', 'icon': '💱', 'desc': '달러-원 환율. 높을수록 원화 약세'},
            'ind_prod':      {'label': '산업생산지수', 'unit': '',   'icon': '🏭', 'desc': '미국 산업생산 활동 수준 지수'},
            'wti':           {'label': 'WTI 유가', 'unit': '$',  'icon': '🛢️', 'desc': '서부 텍사스산 원유 가격(달러/배럴)'},
            'vix':           {'label': 'VIX 공포지수', 'unit': '',   'icon': '😱', 'desc': 'S&P 500 변동성 지수. 높을수록 시장 불안'},
            'sox':           {'label': 'SOX 반도체지수', 'unit': '',  'icon': '💾', 'desc': 'PHLX 반도체 지수. 글로벌 반도체 업황 대표 지표'},
            'xli':           {'label': 'XLI 산업ETF', 'unit': '$',  'icon': '⚙️', 'desc': '미국 산업재 섹터 ETF'},
            'ewy':           {'label': 'EWY 한국ETF', 'unit': '$',  'icon': '🇰🇷', 'desc': 'iShares MSCI South Korea ETF'},
            'smh':           {'label': 'SMH 반도체ETF', 'unit': '$', 'icon': '🔬', 'desc': 'VanEck 반도체 ETF. NVDA, TSMC 등 포함'},
        }

        # 현재값 및 변화율 계산 (각 컬럼별 마지막 유효값 사용)
        # realtime_values가 있으면 카드 현재가를 오늘의 실시간 값으로 override
        indicator_cols = list(indicator_meta.keys())

        indicators_display = []
        for col in indicator_cols:
            col_series = df[col].dropna()
            csv_cur = float(col_series.iloc[-1]) if len(col_series) >= 1 else None
            csv_prv = float(col_series.iloc[-2]) if len(col_series) >= 2 else None

            # 실시간 값 override: 오늘의 현재가 사용 (카드 표시값만 바꿈, 차트/상관관계는 CSV 유지)
            rt_val = realtime_values.get(col)
            if rt_val is not None:
                cur = rt_val
                # 전일 기준: csv 마지막 값을 전월 기준값으로 사용
                prv = csv_cur  # 카드 change = 실시간값 - 이전 월평균
            else:
                cur = csv_cur
                prv = csv_prv

            if cur is not None and prv is not None and prv != 0:
                chg = cur - prv
                chg_pct = chg / abs(prv) * 100
            else:
                chg = None
                chg_pct = None
            meta = indicator_meta[col]
            indicators_display.append({
                'col': col,
                'label': meta['label'],
                'unit': meta['unit'],
                'icon': meta['icon'],
                'desc': meta['desc'],
                'current': cur,
                'change': chg,
                'change_pct': chg_pct,
                'is_realtime': rt_val is not None,
            })


        # 상관관계 히트맵 — NASDAQ / S&P500 / KOSPI 포함
        # yfinance로 주가 지수 월별 데이터 병합
        index_price_meta = {
            'nasdaq': {'label': '📈 NASDAQ',  'ticker': '^IXIC'},
            'sp500':  {'label': '📈 S&P 500', 'ticker': '^GSPC'},
            'kospi':  {'label': '📈 KOSPI',   'ticker': '^KS11'},
        }
        corr_df_base = df[['date'] + indicator_cols].copy()
        try:
            import yfinance as yf
            for col_key, meta in index_price_meta.items():
                hist = yf.download(meta['ticker'], start='1995-01-01', interval='1mo',
                                   progress=False, auto_adjust=True)
                if hist.empty:
                    continue
                close = hist['Close'].squeeze()
                idx_tmp = pd.DataFrame({
                    'date': pd.to_datetime(close.index).to_period('M').to_timestamp(),
                    col_key: close.values.astype(float)
                }).dropna()
                idx_tmp['date'] = idx_tmp['date'].dt.normalize()
                corr_df_base = pd.merge(corr_df_base, idx_tmp, on='date', how='left')
        except Exception:
            pass

        # 전체 컬럼 리스트 (경제지표 + 주가)
        all_corr_cols = indicator_cols + [k for k in index_price_meta if k in corr_df_base.columns]
        corr_matrix = corr_df_base[all_corr_cols].dropna().corr().round(2)

        # 라벨 생성 (주가 지수는 bold 느낌으로 별도 표시)
        all_labels = []
        for c in corr_matrix.columns:
            if c in index_price_meta:
                all_labels.append(index_price_meta[c]['label'])
            else:
                all_labels.append(indicator_meta[c]['label'])

        # 셀 색상 강조: 주가 행/열은 별도 annotation으로 표시
        z_vals = corr_matrix.values.tolist()
        text_vals = corr_matrix.values.round(2).tolist()

        heatmap_fig = go.Figure(go.Heatmap(
            z=z_vals,
            x=all_labels, y=all_labels,
            colorscale='RdBu', zmid=0, zmin=-1, zmax=1,
            text=text_vals,
            texttemplate='%{text}',
            textfont=dict(size=8),
            hoverongaps=False,
            colorbar=dict(len=0.8, thickness=12, title=dict(text='상관계수', side='right')),
        ))

        # 주가 지수 행/열 구분선 (세로/가로 점선)
        n_econ = len(indicator_cols)
        n_total = len(all_corr_cols)
        if n_total > n_econ:
            heatmap_fig.add_shape(
                type='line', x0=n_econ - 0.5, x1=n_econ - 0.5, y0=-0.5, y1=n_total - 0.5,
                line=dict(color='rgba(251,191,36,0.7)', width=1.5, dash='dot')
            )
            heatmap_fig.add_shape(
                type='line', x0=-0.5, x1=n_total - 0.5, y0=n_econ - 0.5, y1=n_econ - 0.5,
                line=dict(color='rgba(251,191,36,0.7)', width=1.5, dash='dot')
            )

        n_idx = len(all_corr_cols)
        heatmap_fig.update_layout(
            template='plotly_dark',
            paper_bgcolor='rgba(0,0,0,0)',
            plot_bgcolor='rgba(0,0,0,0)',
            font=dict(color='#94a3b8', family='Inter', size=9),
            height=max(600, n_idx * 42),
            margin=dict(l=155, r=20, t=30, b=155),
            xaxis=dict(tickangle=-45, tickfont=dict(size=9)),
            yaxis=dict(tickfont=dict(size=9)),
        )
        heatmap_json = heatmap_fig.to_json()

        # 주가-경제지표 핵심 상관관계 Top 테이블 (템플릿에 전달)
        corr_top_rows = []
        stock_cols = [k for k in index_price_meta if k in corr_matrix.columns]
        for sc in stock_cols:
            econ_corrs = corr_matrix.loc[indicator_cols, sc].dropna().sort_values(key=abs, ascending=False)
            for ec, val in econ_corrs.head(3).items():
                corr_top_rows.append({
                    'stock': index_price_meta[sc]['label'],
                    'indicator': indicator_meta[ec]['label'],
                    'corr': float(val),
                    'bar_width': int(abs(val) * 100),
                    'color': '#4ade80' if val > 0 else '#f87171',
                    'sign': '+' if val > 0 else '',
                })

        # 트렌드 차트 (선택 지표 추이, 최근 5년)
        recent = df[df['date'] >= df['date'].max() - pd.DateOffset(years=5)].copy()
        trend_fig = go.Figure()
        trend_cols = ['fed_rate', 'treasury_10y', 'vix']
        trend_colors = ['#38bdf8', '#c084fc', '#f87171']
        for tc, color in zip(trend_cols, trend_colors):
            mask = recent[tc].notna()
            trend_fig.add_trace(go.Scatter(
                x=recent.loc[mask, 'date'].dt.strftime('%Y-%m').tolist(),
                y=recent.loc[mask, tc].tolist(),
                name=indicator_meta[tc]['label'],
                line=dict(color=color, width=2),
                mode='lines',
            ))
        trend_fig.update_layout(
            template='plotly_dark',
            paper_bgcolor='rgba(0,0,0,0)',
            plot_bgcolor='rgba(0,0,0,0)',
            font=dict(color='#94a3b8', family='Inter'),
            height=300,
            margin=dict(l=40, r=20, t=20, b=40),
            legend=dict(orientation='h', y=1.1),
            hovermode='x unified',
        )
        trend_json = trend_fig.to_json()

        # ML 예측 — 캐시 공유 함수 재사용 (6시간 캐시)
        index_predictions = _get_main_index_predictions()
        feature_importance_json = None

        # Feature Importance 차트 — 캐시된 예측이 있을 때만 생성
        try:
            if index_predictions:
                import yfinance as yf
                from sklearn.ensemble import RandomForestClassifier
                from sklearn.model_selection import train_test_split
                from sklearn.preprocessing import StandardScaler

                # FI chart uses same feature set as the prediction model (with _yoy transforms)
                feat_cols = ['fed_rate', 'treasury_10y', 'vix', 'cpi_yoy', 'usd_krw_yoy', 'wti_yoy', 'ind_prod_yoy']
                fi_labels = [
                    indicator_meta.get('fed_rate', {}).get('label', 'Fed 기준금리'),
                    indicator_meta.get('treasury_10y', {}).get('label', '10년 국채'),
                    indicator_meta.get('vix', {}).get('label', 'VIX'),
                    'CPI YoY%', 'USD/KRW YoY%', 'WTI YoY%', '산업생산 YoY%',
                ]

                # Ensure YoY columns exist in df (may not be present without re-computation)
                _trend_src_cols = ['cpi', 'usd_krw', 'wti', 'ind_prod']
                for _c in _trend_src_cols:
                    if f'{_c}_yoy' not in df.columns:
                        df[f'{_c}_yoy'] = df[_c].pct_change(periods=12, fill_method=None) * 100

                # fi 차트도 캐싱
                _fi_cache_key = "fi_json"
                _fi_ts_key = "fi_ts"
                if (
                    _fi_cache_key in _main_predictions_cache
                    and _main_predictions_cache[_fi_ts_key] == _main_predictions_cache["ts"]
                ):
                    feature_importance_json = _main_predictions_cache[_fi_cache_key]
                else:
                    all_fi = []
                    target_indices = [
                        ('^IXIC', '#38bdf8'),
                        ('^GSPC', '#818cf8'),
                        ('^KS11', '#4ade80'),
                    ]
                    for ticker_sym, _ in target_indices:
                        try:
                            hist = yf.download(ticker_sym, start='1995-01-01', interval='1mo',
                                               progress=False, auto_adjust=True)
                            if hist.empty:
                                continue
                            close = hist['Close'].squeeze()
                            idx_df = pd.DataFrame({
                                'date': pd.to_datetime(close.index).to_period('M').to_timestamp(),
                                'price': close.values.astype(float)
                            }).dropna()
                            idx_df['date'] = idx_df['date'].dt.normalize()
                            merged = pd.merge(
                                df[['date'] + feat_cols].dropna(subset=feat_cols),
                                idx_df, on='date', how='inner'
                            ).sort_values('date').reset_index(drop=True)
                            merged['target'] = (merged['price'].shift(-1) > merged['price']).astype(int)
                            merged = merged.dropna()
                            if len(merged) < 30:
                                continue
                            X, y = merged[feat_cols].values, merged['target'].values
                            sc = StandardScaler()
                            Xs = sc.fit_transform(X)
                            X_tr, X_te, y_tr, y_te = train_test_split(Xs[:-12], y[:-12], test_size=0.2, random_state=42)
                            clf = RandomForestClassifier(200, max_depth=5, random_state=42)
                            clf.fit(X_tr, y_tr)
                            all_fi.append(clf.feature_importances_)
                        except Exception:
                            continue

                    if all_fi:
                        avg_fi = np.mean(all_fi, axis=0)
                        fi_sorted = sorted(zip(fi_labels, avg_fi.tolist()), key=lambda x: x[1], reverse=True)
                        fi_fig = go.Figure(go.Bar(
                            x=[v for _, v in fi_sorted],
                            y=[l for l, _ in fi_sorted],
                            orientation='h',
                            marker=dict(
                                color=[f'rgba(56,189,248,{min(1.0, 0.35 + v * 2.5):.2f})' for _, v in fi_sorted]
                            ),
                            text=[f'{v:.3f}' for _, v in fi_sorted],
                            textposition='outside',
                        ))
                        fi_fig.update_layout(
                            template='plotly_dark',
                            paper_bgcolor='rgba(0,0,0,0)',
                            plot_bgcolor='rgba(0,0,0,0)',
                            font=dict(color='#94a3b8', family='Inter', size=11),
                            height=280,
                            margin=dict(l=150, r=60, t=20, b=20),
                            xaxis_title='평균 중요도',
                        )
                        feature_importance_json = fi_fig.to_json()
                        _main_predictions_cache[_fi_cache_key] = feature_importance_json
                        _main_predictions_cache[_fi_ts_key] = _main_predictions_cache["ts"]
        except Exception as e:
            print(f"[eco-indicators] FI chart error: {e}")

        data_start = df['date'].min().strftime('%Y-%m')
        data_end = df['date'].max().strftime('%Y-%m')

        return templates.TemplateResponse("economic_indicators.html", {
            "request": request,
            "selected_ticker": "",
            "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
            "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
            "indicators_display": indicators_display,
            "heatmap_json": heatmap_json,
            "corr_top_rows": corr_top_rows,
            "trend_json": trend_json,
            "feature_importance_json": feature_importance_json,
            "index_predictions": index_predictions,
            "data_start": data_start,
            "data_end": data_end,
            "error": None,
        })
    except Exception as e:
        return templates.TemplateResponse("economic_indicators.html", {
            "request": request,
            "selected_ticker": "",
            "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
            "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
            "error": str(e),
        })


@app.get("/reality-gap", response_class=HTMLResponse)
async def reality_gap_page(request: Request):
    """Reality Gap Score — 주가 vs 펀더멘털 괴리 탐지 (GHA가 매일 계산한 스냅샷 렌더)"""
    import plotly.graph_objects as go
    import json as _json

    path = os.path.join(BASE_DIR, "static", "reality_gap.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = _json.load(f)
    except Exception as e:
        logger.warning(f"reality_gap.json 로드 실패: {e}")
        data = {"stocks": [], "total_stocks": 0, "generated_at_kst": "", "summary": {}}

    stocks = data.get("stocks", [])
    pos_stocks = [s for s in stocks if s.get("label") == "positive_gap"][:6]
    neg_stocks = [s for s in stocks if s.get("label") == "negative_gap"][:6]
    theme_stocks = [s for s in stocks if s.get("label") == "theme_premium"][:6]

    # 산점도 (X=가격모멘텀, Y=펀더멘털모멘텀, 색=label)
    scatter_html = ""
    if stocks:
        fig = go.Figure()
        groups = {
            "positive_gap":   ("💎 저평가 후보",  "#4ade80"),
            "theme_premium":  ("🎢 테마 프리미엄", "#facc15"),
            "negative_gap":   ("⚠️ 과열 경계",    "#f87171"),
            "aligned":        ("일치",            "#475569"),
        }
        for label, (label_name, color) in groups.items():
            pts = [s for s in stocks if s.get("label") == label]
            if not pts:
                continue
            fig.add_trace(go.Scatter(
                x=[s["price_raw"] for s in pts],
                y=[s["fund_raw"] for s in pts],
                mode="markers+text" if label != "aligned" else "markers",
                text=[s["name"] for s in pts] if label != "aligned" else None,
                textposition="top center",
                textfont=dict(size=9, color=color),
                name=label_name,
                marker=dict(size=11, color=color, opacity=0.85,
                            line=dict(width=1, color="rgba(255,255,255,0.25)")),
                customdata=[[s["name"], s["ticker"], s["score"]] for s in pts],
                hovertemplate="%{customdata[0]} (%{customdata[1]})<br>Score: %{customdata[2]:+.0f}<extra></extra>",
            ))
        # 4분면 구분선 + 라벨
        fig.add_hline(y=0, line=dict(color="rgba(148,163,184,0.3)", dash="dash"), layer="below")
        fig.add_vline(x=0, line=dict(color="rgba(148,163,184,0.3)", dash="dash"), layer="below")
        fig.add_annotation(x=-1.55, y=-0.99, text="↙ 주약↓·펀더↓", showarrow=False, font=dict(color="#64748b", size=10))
        fig.add_annotation(x=1.55, y=0.99, text="↗ 주약↑·펀더↑", showarrow=False, font=dict(color="#64748b", size=10))
        fig.add_annotation(x=-1.55, y=0.99, text="💎 Positive Gap (저평가 후보)", showarrow=False, font=dict(color="#4ade80", size=11))
        fig.add_annotation(x=1.55, y=-0.99, text="⚠️ Negative Gap (과열 경계)", showarrow=False, font=dict(color="#f87171", size=11))
        fig.update_layout(
            title="가격 모멘텀 vs 펀더멘털 모멘텀",
            template="plotly_dark",
            paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
            font=dict(color="#94a3b8", family="Inter"),
            margin=dict(l=30, r=30, t=40, b=40),
            xaxis=dict(title="가격 모멘텀 (20/60일, 섹터 대비)", gridcolor="rgba(148,163,184,0.08)", zerolinecolor="rgba(148,163,184,0.3)"),
            yaxis=dict(title="펀더멘털 모멘텀 (매출/영업/마진/FCF)", gridcolor="rgba(148,163,184,0.08)", zerolinecolor="rgba(148,163,184,0.3)"),
            showlegend=True, legend=dict(orientation="h", yanchor="bottom", y=1.02),
            height=520,
        )
        scatter_html = plotly.utils.PlotlyJSONEncoder().to_json(fig) if False else fig.to_html(full_html=False, include_plotlyjs="cdn", config={"displayModeBar": False})

    return templates.TemplateResponse("reality_gap.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
        "data": data,
        "pos_stocks": pos_stocks,
        "neg_stocks": neg_stocks,
        "theme_stocks": theme_stocks,
        "scatter_html": scatter_html,
        "og_image":       "/static/og-image.png",
    })


@app.get("/market-analysis", response_class=HTMLResponse)
async def market_analysis_hub(request: Request):
    """Market Analysis Hub Page"""
    return templates.TemplateResponse("market_analysis.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
    })


@app.get("/portfolio", response_class=HTMLResponse)
async def portfolio_hub(request: Request):
    """Portfolio Hub Page"""
    return templates.TemplateResponse("portfolio_hub.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
    })


# ── Blog Helper Functions ──────────────────────────────────────────
BLOG_DATA_FILE = os.path.join(BASE_DIR, "static", "blog_posts.json")
_blog_cache: dict = {"data": None, "ts": 0}
_BLOG_CACHE_TTL = 3600  # 1 hour

def get_blog_posts():
    """Load all blog posts from JSON, sorted by date desc."""
    now = time.time()
    if _blog_cache["data"] is not None and now - _blog_cache["ts"] < _BLOG_CACHE_TTL:
        return _blog_cache["data"]
    try:
        with open(BLOG_DATA_FILE, 'r', encoding='utf-8') as f:
            posts = json.load(f)
        posts.sort(key=lambda p: p.get('date_published', ''), reverse=True)
        _blog_cache["data"] = posts
        _blog_cache["ts"] = now
        return posts
    except Exception as e:
        print(f"Blog load error: {e}")
        return []

def get_blog_post(slug: str):
    """Get a single blog post by slug."""
    posts = get_blog_posts()
    return next((p for p in posts if p.get('slug') == slug), None)


@app.get("/blog", response_class=HTMLResponse)
async def blog_list(request: Request):
    """Blog listing page"""
    posts = get_blog_posts()
    return templates.TemplateResponse("blog_list.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
        "posts": posts
    })

@app.get("/blog/{slug}", response_class=HTMLResponse)
async def blog_detail(request: Request, slug: str):
    """Individual blog post page"""
    post = get_blog_post(slug)
    if not post:
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url="/blog", status_code=302)

    # Get other posts for "related" section
    all_posts = get_blog_posts()
    related = [p for p in all_posts if p['slug'] != slug][:3]

    return templates.TemplateResponse("blog_post.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
        "post": post,
        "related_posts": related
    })


def _calc_pick_performance(picks_history: list) -> dict:
    """
    picks_history 전체에서 누적 적중률·평균 수익률·최고·최저 픽을 계산합니다.
    return_pct 가 None 인 픽은 집계에서 제외합니다.
    """
    all_picks_scored = []
    for entry in picks_history:
        date = entry.get("date", "")
        for pick in entry.get("us_picks", []) + entry.get("kr_picks", []):
            rp = pick.get("return_pct")
            if rp is not None:
                all_picks_scored.append({**pick, "date": date})

    if not all_picks_scored:
        return {}

    total = len(all_picks_scored)
    wins  = sum(1 for p in all_picks_scored if p["return_pct"] >= 0)
    avg_r = sum(p["return_pct"] for p in all_picks_scored) / total

    best  = max(all_picks_scored, key=lambda p: p["return_pct"])
    worst = min(all_picks_scored, key=lambda p: p["return_pct"])

    # 날짜별 평균 수익률 (성과 바용)
    date_perf: dict = {}
    for p in all_picks_scored:
        d = p["date"]
        if d not in date_perf:
            date_perf[d] = []
        date_perf[d].append(p["return_pct"])
    date_avg = {
        d: round(sum(v) / len(v), 2)
        for d, v in sorted(date_perf.items(), reverse=True)
    }

    return {
        "total_picks":  total,
        "wins":         wins,
        "win_rate":     round(wins / total * 100, 1),
        "avg_return":   round(avg_r, 2),
        "best":         best,
        "worst":        worst,
        "days_tracked": len(date_avg),
        "date_avg":     date_avg,   # {date: avg_return_pct}
    }


@app.get("/stock-discovery", response_class=HTMLResponse)
async def stock_discovery(request: Request):
    """AI 앙상블 종목 발굴 페이지 — 매일 오전 8시 KST 추천 3종목 (US + KR)"""
    try:
        picks_data = stock_discovery_manager.get_latest_picks()
        picks_history = picks_data.get("picks_history", [])
    except Exception as e:
        logger.warning(f"종목 발굴 데이터 로드 실패: {e}")
        picks_history = []

    performance = _calc_pick_performance(picks_history)

    return templates.TemplateResponse("stock_discovery.html", {
        "request":        request,
        "selected_ticker": "",
        "us_tickers":     get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers":     get_popular_tickers(KR_CANDIDATES, 'kr'),
        "picks_history":  picks_history,
        "performance":    performance,
        "og_image":       "/static/og-image.png",
    })


# ── Daily Report Snapshot Helpers ─────────────────────────────────────────────
_DR_SNAPSHOT_DIR = os.path.join(BASE_DIR, "static", "daily_reports")


def _dr_snapshot_path(date_iso: str) -> str:
    return os.path.join(_DR_SNAPSHOT_DIR, f"{date_iso}.json")


def _save_dr_snapshot(date_iso: str, data: dict):
    """Save daily report data as JSON snapshot (best-effort)."""
    try:
        os.makedirs(_DR_SNAPSHOT_DIR, exist_ok=True)
        path = _dr_snapshot_path(date_iso)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception as e:
        print(f"[daily-report] snapshot save error: {e}")


def _load_dr_snapshot(date_iso: str) -> dict | None:
    """Load a past daily report snapshot. Returns None if not found."""
    path = _dr_snapshot_path(date_iso)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"[daily-report] snapshot load error: {e}")
        return None


def _recent_dr_dates(n: int = 7) -> list[str]:
    """Return list of dates (ISO) that have saved snapshots, sorted desc."""
    try:
        os.makedirs(_DR_SNAPSHOT_DIR, exist_ok=True)
        files = sorted(
            [f[:-5] for f in os.listdir(_DR_SNAPSHOT_DIR) if f.endswith(".json")],
            reverse=True,
        )
        return files[:n]
    except Exception:
        return []


def _build_dr_context(request: Request, date_iso: str, data: dict) -> dict:
    """Build template context dict from snapshot data."""
    return {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, "us"),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, "kr"),
        "report_date": data.get("report_date", date_iso),
        "report_date_iso": date_iso,
        "indices": data.get("indices", []),
        "fear_greed": data.get("fear_greed", {}),
        "key_metrics": data.get("key_metrics", []),
        "sectors": data.get("sectors", []),
        "top_gainers": data.get("top_gainers", []),
        "top_losers": data.get("top_losers", []),
        "predictions": data.get("predictions", []),
        "news_data": news_manager.get_latest_news(),
        "recent_dates": _recent_dr_dates(),
        "error": None,
    }


@app.get("/daily-report", response_class=HTMLResponse)
async def daily_report_redirect(request: Request):
    """Redirect /daily-report to today's dated permalink."""
    from fastapi.responses import RedirectResponse
    today = datetime.now().strftime("%Y-%m-%d")
    return RedirectResponse(url=f"/daily-report/{today}", status_code=302)


@app.get("/daily-report/{date}", response_class=HTMLResponse)
async def daily_report(request: Request, date: str):
    """AI Daily Market Report with date-based permalink for sharing & archiving."""
    import yfinance as yf
    import numpy as np

    # Validate date format
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url="/daily-report", status_code=302)

    today_iso = datetime.now().strftime("%Y-%m-%d")
    is_today = (date == today_iso)

    # For past dates, serve snapshot if available
    if not is_today:
        snapshot = _load_dr_snapshot(date)
        if snapshot:
            return templates.TemplateResponse(
                "daily_report.html", _build_dr_context(request, date, snapshot)
            )
        # Past date with no snapshot → redirect to today
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url="/daily-report", status_code=302)

    report_date = datetime.now().strftime("%Y년 %m월 %d일")
    report_date_iso = date
    error = None

    try:
        # 1. Major Indices
        index_list = [
            ("^GSPC", "S&P 500"), ("^IXIC", "NASDAQ"), ("^DJI", "Dow Jones"),
            ("^KS11", "KOSPI"), ("^KQ11", "KOSDAQ")
        ]
        indices = []
        for tick, name in index_list:
            current, change, change_pct = utils.get_index_data(tick)
            if current is not None:
                indices.append({
                    'ticker': tick, 'name': name,
                    'current': current, 'change': change, 'change_pct': change_pct
                })

        # 2. Fear & Greed Score (simplified)
        fear_greed = {'score': 50, 'label': 'Neutral', 'color': '#eab308',
                      'momentum': 50, 'volatility': 50, 'strength': 50}
        try:
            sp500 = yf.Ticker("^GSPC")
            vix_ticker = yf.Ticker("^VIX")
            sp500_hist = sp500.history(period="2y")
            vix_hist = vix_ticker.history(period="1d")

            if not sp500_hist.empty and not vix_hist.empty:
                sp_close = sp500_hist['Close']
                sma_125 = sp_close.rolling(window=125).mean()
                mom_pct = (sp_close.iloc[-1] - sma_125.iloc[-1]) / sma_125.iloc[-1]
                mom_score = max(0, min(100, ((mom_pct + 0.1) / 0.2 * 100)))

                vix_val = vix_hist['Close'].iloc[-1]
                vix_score = max(0, min(100, 100 - (vix_val - 12) / (35 - 12) * 100))

                delta = sp_close.diff()
                gain = (delta.where(delta > 0, 0)).ewm(alpha=1/14, adjust=False).mean()
                loss = (-delta.where(delta < 0, 0)).ewm(alpha=1/14, adjust=False).mean()
                rs = gain / loss
                rsi = 100 - (100 / (1 + rs))
                rsi_val = rsi.iloc[-1]
                rsi_score = max(0, min(100, (rsi_val - 30) / 40 * 100))

                final_score = int(mom_score * 0.4 + vix_score * 0.4 + rsi_score * 0.2)

                if final_score < 25:
                    label, color = "Extreme Fear", "#ef4444"
                elif final_score < 45:
                    label, color = "Fear", "#f97316"
                elif final_score < 55:
                    label, color = "Neutral", "#eab308"
                elif final_score < 75:
                    label, color = "Greed", "#84cc16"
                else:
                    label, color = "Extreme Greed", "#22c55e"

                fear_greed = {
                    'score': final_score, 'label': label, 'color': color,
                    'momentum': int(mom_score), 'volatility': int(vix_score), 'strength': int(rsi_score)
                }
        except Exception:
            pass

        # 3. Key Metrics (VIX, USD/KRW, WTI, Gold)
        key_metrics = []
        metric_tickers = [
            ("^VIX", "VIX 공포지수"), ("KRW=X", "USD/KRW"),
            ("CL=F", "WTI 유가"), ("GC=F", "금 (Gold)")
        ]
        for tick, label in metric_tickers:
            try:
                t = yf.Ticker(tick)
                hist = t.history(period="5d")
                if not hist.empty and len(hist) >= 2:
                    cur = hist['Close'].iloc[-1]
                    prev = hist['Close'].iloc[-2]
                    chg_pct = (cur - prev) / prev * 100 if prev != 0 else 0
                    key_metrics.append({
                        'label': label,
                        'value': "{:,.2f}".format(cur) if cur < 10000 else "{:,.0f}".format(cur),
                        'change_pct': chg_pct
                    })
            except Exception:
                pass

        # 4. Sector Performance
        sectors = []
        try:
            perf_data = utils.get_sector_performance()
            for item in perf_data:
                sectors.append({
                    'ticker': item['ticker'],
                    'name': item['name'],
                    'rs': item['rs_1m']
                })
        except Exception:
            pass

        # 5. Top Gainers/Losers from tracked stocks
        top_gainers = []
        top_losers = []
        try:
            all_candidates = US_CANDIDATES + KR_CANDIDATES
            tickers_str = " ".join([t[0] for t in all_candidates])
            data = yf.download(tickers_str, period="2d", progress=False)

            if not data.empty and 'Close' in data:
                close_data = data['Close']
                name_map = {t[0]: t[1] for t in all_candidates}
                changes = []

                for ticker in close_data.columns:
                    series = close_data[ticker].dropna()
                    if len(series) >= 2:
                        cur = series.iloc[-1]
                        prev = series.iloc[-2]
                        pct = (cur - prev) / prev * 100 if prev != 0 else 0
                        changes.append({
                            'ticker': ticker,
                            'name': name_map.get(ticker, ticker),
                            'change_pct': pct
                        })

                changes.sort(key=lambda x: x['change_pct'], reverse=True)
                top_gainers = changes[:5]
                top_losers = sorted(changes, key=lambda x: x['change_pct'])[:5]
        except Exception:
            pass

        # 6. AI Predictions (cached)
        predictions = _get_main_index_predictions()

        # 7. News
        news_data = news_manager.get_latest_news()

        # Save snapshot for today (enables past-date permalinks)
        snapshot = {
            "report_date": report_date,
            "indices": indices,
            "fear_greed": fear_greed,
            "key_metrics": key_metrics,
            "sectors": sectors,
            "top_gainers": top_gainers,
            "top_losers": top_losers,
            "predictions": predictions,
        }
        _save_dr_snapshot(report_date_iso, snapshot)

        return templates.TemplateResponse("daily_report.html", {
            "request": request,
            "selected_ticker": "",
            "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
            "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
            "report_date": report_date,
            "report_date_iso": report_date_iso,
            "indices": indices,
            "fear_greed": fear_greed,
            "key_metrics": key_metrics,
            "sectors": sectors,
            "top_gainers": top_gainers,
            "top_losers": top_losers,
            "predictions": predictions,
            "news_data": news_data,
            "recent_dates": _recent_dr_dates(),
            "error": None
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return templates.TemplateResponse("daily_report.html", {
            "request": request,
            "selected_ticker": "",
            "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
            "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
            "report_date": report_date,
            "report_date_iso": report_date_iso,
            "recent_dates": _recent_dr_dates(),
            "error": str(e)
        })


@app.get("/compare", response_class=HTMLResponse)
async def compare_stocks(request: Request, t1: str = "", t2: str = "", t3: str = "", t4: str = ""):
    """Stock Comparison Page - compare up to 4 stocks"""
    import plotly.graph_objects as go
    import yfinance as yf

    tickers_raw = [t.strip().upper() for t in [t1, t2, t3, t4] if t.strip()]
    stocks = []
    error = None
    chart_json = {}
    compare_colors = ['#38bdf8', '#c084fc', '#4ade80', '#fbbf24']

    if len(tickers_raw) >= 2:
        try:
            for i, tick in enumerate(tickers_raw[:4]):
                ctx = get_analysis_context(tick)
                if ctx:
                    ctx['color'] = compare_colors[i % len(compare_colors)]
                    stocks.append(ctx)

            if len(stocks) < 2:
                error = "비교를 위해 최소 2개 유효 종목이 필요합니다."
            else:
                # Normalized price chart (3 months)
                tickers_str = " ".join([s['ticker'] for s in stocks])
                data = yf.download(tickers_str, period="3mo", progress=False)

                fig = go.Figure()
                if not data.empty and 'Close' in data:
                    close_data = data['Close']
                    for idx, s in enumerate(stocks):
                        tick = s['ticker']
                        if tick in close_data.columns:
                            series = close_data[tick].dropna()
                        elif len(stocks) == 1 or (len(tickers_raw) == 2 and hasattr(close_data, 'name')):
                            series = close_data.dropna()
                        else:
                            continue
                        if len(series) > 0:
                            normalized = (series / series.iloc[0]) * 100
                            fig.add_trace(go.Scatter(
                                x=[str(d) for d in normalized.index],
                                y=normalized.tolist(),
                                name=s['ticker'],
                                line=dict(color=s['color'], width=2.5),
                                mode='lines'
                            ))

                fig.update_layout(
                    template='plotly_dark',
                    paper_bgcolor='rgba(0,0,0,0)',
                    plot_bgcolor='rgba(0,0,0,0)',
                    font=dict(color='#94a3b8', family='Inter'),
                    height=400,
                    margin=dict(l=40, r=20, t=20, b=40),
                    legend=dict(orientation='h', y=1.08),
                    hovermode='x unified',
                    yaxis_title='정규화 가격 (%)',
                )
                chart_json = fig.to_dict()

        except Exception as e:
            error = f"데이터를 가져오는 중 오류가 발생했습니다: {str(e)}"

    return templates.TemplateResponse("compare.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
        "tickers": tickers_raw,
        "stocks": stocks,
        "chart_json": chart_json,
        "error": error
    })


@app.get("/portfolio-simulator", response_class=HTMLResponse)
async def portfolio_simulator(request: Request, tickers: str = "", weights: str = "", amount: float = 10000):
    """Portfolio Simulator with backtest"""
    import yfinance as yf
    import numpy as np
    import plotly.graph_objects as go

    result = None
    value_chart_json = {}
    alloc_chart_json = {}
    drawdown_chart_json = {}
    portfolio_items = []
    error = None

    ticker_list = [t.strip().upper() for t in tickers.split(',') if t.strip()] if tickers else []
    weight_list = []
    if weights:
        try:
            weight_list = [float(w.strip()) for w in weights.split(',') if w.strip()]
        except ValueError:
            pass

    # Build portfolio items for template
    for i, t in enumerate(ticker_list):
        w = weight_list[i] if i < len(weight_list) else 0
        portfolio_items.append({'ticker': t, 'weight': int(w)})

    if len(ticker_list) >= 2 and len(weight_list) == len(ticker_list):
        try:
            total_weight = sum(weight_list)
            if total_weight <= 0:
                raise ValueError("비중 합계가 0보다 커야 합니다.")

            # Normalize weights
            norm_weights = [w / total_weight for w in weight_list]

            # Download 1 year data
            tickers_str = " ".join(ticker_list)
            data = yf.download(tickers_str, period="1y", progress=False)

            if data.empty or 'Close' not in data:
                raise ValueError("데이터를 가져올 수 없습니다.")

            close_data = data['Close']

            # Handle single vs multi ticker
            if len(ticker_list) == 2 and not hasattr(close_data, 'columns'):
                close_data = pd.DataFrame(close_data)

            # Calculate daily returns for portfolio
            returns_dict = {}
            valid_tickers = []
            for tick in ticker_list:
                if tick in close_data.columns:
                    series = close_data[tick].dropna()
                    if len(series) > 10:
                        returns_dict[tick] = series.pct_change().dropna()
                        valid_tickers.append(tick)

            if len(valid_tickers) < 2:
                raise ValueError("유효한 종목이 2개 미만입니다.")

            # Align dates
            returns_df = pd.DataFrame(returns_dict).dropna()
            if returns_df.empty:
                raise ValueError("공통 거래일이 없습니다.")

            # Portfolio daily returns
            valid_weights = []
            for t in valid_tickers:
                idx = ticker_list.index(t)
                valid_weights.append(norm_weights[idx])

            vw_sum = sum(valid_weights)
            valid_weights = [w / vw_sum for w in valid_weights]

            port_returns = (returns_df[valid_tickers] * valid_weights).sum(axis=1)

            # Cumulative value
            cum_value = (1 + port_returns).cumprod() * amount
            final_value = cum_value.iloc[-1]
            total_return = (final_value / amount - 1) * 100

            # Max drawdown
            running_max = cum_value.cummax()
            drawdown = (cum_value - running_max) / running_max * 100
            mdd = drawdown.min()

            # Sharpe ratio (annualized, risk-free = 4%)
            annual_return = port_returns.mean() * 252
            annual_vol = port_returns.std() * np.sqrt(252)
            sharpe = (annual_return - 0.04) / annual_vol if annual_vol > 0 else 0

            # Holdings performance
            holdings = []
            for i, tick in enumerate(valid_tickers):
                series = close_data[tick].dropna()
                invested = amount * valid_weights[i]
                cur_value = invested * (series.iloc[-1] / series.iloc[0])
                ret = (cur_value / invested - 1) * 100
                holdings.append({
                    'ticker': tick,
                    'weight': round(valid_weights[i] * 100, 1),
                    'invested': invested,
                    'current_value': cur_value,
                    'return_pct': ret,
                    'pnl': cur_value - invested,
                })

            result = {
                'initial': amount,
                'final': final_value,
                'total_return': total_return,
                'mdd': mdd,
                'sharpe': sharpe,
                'holdings': holdings,
            }

            # Value Chart
            fig_val = go.Figure()
            fig_val.add_trace(go.Scatter(
                x=[str(d) for d in cum_value.index],
                y=cum_value.tolist(),
                name='포트폴리오',
                line=dict(color='#38bdf8', width=2.5),
                fill='tozeroy',
                fillcolor='rgba(56,189,248,0.08)',
            ))
            fig_val.update_layout(
                template='plotly_dark',
                paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)',
                font=dict(color='#94a3b8', family='Inter'),
                height=380, margin=dict(l=50, r=20, t=20, b=40),
                yaxis_title='가치 ($)', hovermode='x unified', showlegend=False,
            )
            value_chart_json = fig_val.to_dict()

            # Allocation Pie
            fig_alloc = go.Figure(go.Pie(
                labels=[h['ticker'] for h in holdings],
                values=[h['weight'] for h in holdings],
                hole=0.5,
                textinfo='label+percent',
                marker=dict(colors=['#38bdf8', '#c084fc', '#4ade80', '#fbbf24', '#f87171',
                                    '#fb923c', '#a78bfa', '#34d399', '#fde047', '#94a3b8']),
            ))
            fig_alloc.update_layout(
                paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)',
                font=dict(color='#94a3b8', family='Inter', size=11),
                height=300, margin=dict(l=20, r=20, t=20, b=20), showlegend=False,
            )
            alloc_chart_json = fig_alloc.to_dict()

            # Drawdown Chart
            fig_dd = go.Figure()
            fig_dd.add_trace(go.Scatter(
                x=[str(d) for d in drawdown.index],
                y=drawdown.tolist(),
                name='Drawdown',
                line=dict(color='#f87171', width=1.5),
                fill='tozeroy',
                fillcolor='rgba(248,113,113,0.1)',
            ))
            fig_dd.update_layout(
                template='plotly_dark',
                paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)',
                font=dict(color='#94a3b8', family='Inter'),
                height=300, margin=dict(l=50, r=20, t=20, b=40),
                yaxis_title='낙폭 (%)', hovermode='x unified', showlegend=False,
            )
            drawdown_chart_json = fig_dd.to_dict()

        except Exception as e:
            error = str(e)

    return templates.TemplateResponse("portfolio_sim.html", {
        "request": request,
        "selected_ticker": "",
        "us_tickers": get_popular_tickers(US_CANDIDATES, 'us'),
        "kr_tickers": get_popular_tickers(KR_CANDIDATES, 'kr'),
        "initial_amount": amount,
        "portfolio_items": portfolio_items,
        "result": result,
        "value_chart_json": value_chart_json,
        "alloc_chart_json": alloc_chart_json,
        "drawdown_chart_json": drawdown_chart_json,
        "error": error,
    })


@app.post("/api/newsletter", response_class=HTMLResponse)
async def newsletter_subscribe(request: Request, email: str = Form(...)):
    """Newsletter subscription - save to JSON file"""
    import re
    email = email.strip().lower()

    # Validate email
    if not re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', email):
        return HTMLResponse(
            '<div style="color:#f87171;font-size:0.82rem;">❌ 유효한 이메일을 입력해주세요.</div>',
            status_code=400
        )

    subscribers_file = os.path.join(BASE_DIR, "static", "newsletter_subscribers.json")
    try:
        subscribers = []
        if os.path.exists(subscribers_file):
            with open(subscribers_file, 'r', encoding='utf-8') as f:
                subscribers = json.load(f)

        # Check duplicate
        if any(s.get('email') == email for s in subscribers):
            return HTMLResponse(
                '<div style="color:#fbbf24;font-size:0.82rem;">⚠️ 이미 구독 중인 이메일입니다.</div>'
            )

        subscribers.append({
            'email': email,
            'subscribed_at': datetime.now().isoformat(),
            'active': True
        })

        with open(subscribers_file, 'w', encoding='utf-8') as f:
            json.dump(subscribers, f, ensure_ascii=False, indent=2)

        return HTMLResponse(
            '<div style="color:#4ade80;font-size:0.82rem;">✅ 구독 완료! 매주 월요일 오전 시장 요약 이메일을 보내드립니다.</div>'
        )
    except Exception as e:
        print(f"Newsletter error: {e}")
        return HTMLResponse(
            '<div style="color:#f87171;font-size:0.82rem;">❌ 오류가 발생했습니다. 다시 시도해주세요.</div>',
            status_code=500
        )


@app.get("/robots.txt", response_class=PlainTextResponse)
@app.head("/robots.txt", response_class=PlainTextResponse)
async def robots():
    """Serve robots.txt"""
    import os
    robots_path = os.path.join("static", "robots.txt")
    if os.path.exists(robots_path):
        with open(robots_path, "r", encoding="utf-8") as f:
            content = f.read()
    else:
        content = "User-agent: *\nAllow: /"
    return content

@app.get("/privacy-policy", response_class=HTMLResponse)
async def privacy_policy(request: Request):
    """Privacy Policy Page"""
    return templates.TemplateResponse("privacy_policy.html", {"request": request})

@app.get("/terms-of-service", response_class=HTMLResponse)
async def terms_of_service(request: Request):
    """Terms of Service Page"""
    return templates.TemplateResponse("terms.html", {"request": request})

@app.get("/sitemap.xml")
async def sitemap():
    """Generate and serve dynamic sitemap.xml"""
    from datetime import datetime
    from fastapi.responses import Response
    
    base_url = "https://www.stock-insight.app"
    today = datetime.now().strftime("%Y-%m-%d")
    
    # Build sitemap XML
    sitemap_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
        xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
        xsi:schemaLocation="http://www.sitemaps.org/schemas/sitemap/0.9
        http://www.sitemaps.org/schemas/sitemap/0.9/sitemap.xsd">
    <!-- 메인 페이지 -->
    <url>
        <loc>{base_url}/</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>1.0</priority>
    </url>
    <url>
        <loc>{base_url}/stock-discovery</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>0.9</priority>
    </url>
    <url>
        <loc>{base_url}/daily-report</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>0.9</priority>
    </url>
    <url>
        <loc>{base_url}/tools</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/yield-calculator</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/per-calculator</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/target-price-calculator</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/compound-calculator</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/dividend-calculator</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/bep-calculator</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/reit-explorer</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/fear-greed-index</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/exchange-rate</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/etf-explorer</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/privacy-policy</loc>
        <lastmod>{today}</lastmod>
        <changefreq>monthly</changefreq>
        <priority>0.5</priority>
    </url>
    <url>
        <loc>{base_url}/terms-of-service</loc>
        <lastmod>{today}</lastmod>
        <changefreq>monthly</changefreq>
        <priority>0.5</priority>
    </url>
    <url>
        <loc>{base_url}/sector-analysis</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/sentiment-analysis</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/economic-indicators</loc>
        <lastmod>{today}</lastmod>
        <changefreq>monthly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/reality-gap</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>0.9</priority>
    </url>
    <url>
        <loc>{base_url}/compare</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/portfolio-simulator</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/market-analysis</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/portfolio</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/rental-yield-calculator</loc>
        <lastmod>{today}</lastmod>
        <changefreq>monthly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/jeonse-calculator</loc>
        <lastmod>{today}</lastmod>
        <changefreq>monthly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/mortgage-calculator</loc>
        <lastmod>{today}</lastmod>
        <changefreq>monthly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>{base_url}/realestate-vs-stock</loc>
        <lastmod>{today}</lastmod>
        <changefreq>monthly</changefreq>
        <priority>0.9</priority>
    </url>
    <url>
        <loc>{base_url}/reit-explorer</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.8</priority>
    </url>
"""

    # Add ALL tracked US stocks with clean URLs
    for tick, name in US_CANDIDATES:
        sitemap_xml += f"""    <url>
        <loc>{base_url}/stock/{tick}</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>0.9</priority>
    </url>
"""

    # Add ALL tracked Korean stocks with clean URLs
    for tick, name in KR_CANDIDATES:
        sitemap_xml += f"""    <url>
        <loc>{base_url}/stock/{tick}</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>0.9</priority>
    </url>
"""

    # Extended high-search-volume stock URLs (not in main candidates list)
    SITEMAP_EXTRA_US = [
        "SOFI", "RIVN", "LCID", "NIO", "BABA", "PDD", "SNOW", "RBLX",
        "HOOD", "AFRM", "UPST", "SMCI", "ARM", "AVGO", "TSM",
    ]
    SITEMAP_EXTRA_KR = [
        "003550.KS",  # LG
        "096770.KS",  # SK이노베이션
        "017670.KS",  # SK텔레콤
        "066570.KS",  # LG전자
        "030200.KS",  # KT
        "316140.KS",  # 우리금융지주
        "323410.KS",  # 카카오뱅크
        "034730.KS",  # SK
        "011170.KS",  # 롯데케미칼
        "000810.KS",  # 삼성화재
        "086520.KQ",  # 에코프로
        "196170.KQ",  # 알테오젠
        "028300.KQ",  # HLB
        "035900.KQ",  # JYP Ent.
        "352820.KQ",  # 하이브
    ]
    existing_ticks = {t for t, _ in US_CANDIDATES + KR_CANDIDATES}
    for tick in SITEMAP_EXTRA_US + SITEMAP_EXTRA_KR:
        if tick not in existing_ticks:
            sitemap_xml += f"""    <url>
        <loc>{base_url}/stock/{tick}</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>0.85</priority>
    </url>
"""

    
    # Add dated daily report permalinks
    for dr_date in _recent_dr_dates(30):
        sitemap_xml += f"""    <url>
        <loc>{base_url}/daily-report/{dr_date}</loc>
        <lastmod>{dr_date}</lastmod>
        <changefreq>never</changefreq>
        <priority>0.85</priority>
    </url>
"""

    # Add blog listing page
    sitemap_xml += f"""    <url>
        <loc>{base_url}/blog</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.8</priority>
    </url>
"""

    # Add individual blog posts
    for post in get_blog_posts():
        slug = post.get('slug', '')
        post_date = post.get('date_modified', today)
        sitemap_xml += f"""    <url>
        <loc>{base_url}/blog/{slug}</loc>
        <lastmod>{post_date}</lastmod>
        <changefreq>monthly</changefreq>
        <priority>0.7</priority>
    </url>
"""

    sitemap_xml += "</urlset>"

    return Response(content=sitemap_xml, media_type="application/xml")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)

