import yfinance as yf
import pandas as pd
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
from deep_translator import GoogleTranslator
import requests
from bs4 import BeautifulSoup
import random
import os

# Banner Configuration
BANNERS = [
    {
        "url": "https://promptgenie.kr",
        "img": "/static/promptgenie_banner_234x60.png",
        "title": "PromptGenie - AI 프롬프트 라이브러리",
        "alt": "PromptGenie 배너"
    },
    {
        "url": "https://unsedam.kr",
        "img": "https://unsedam.kr/static/images/banner_link_234x60.png",
        "title": "운세담 - 2026 무료 토정비결 & AI 사주",
        "alt": "운세담 배너"
    },
    {
        "url": "https://vibecheck.page",
        "img": "https://vibecheck.page/images/vibecheck_banner_234x60.png",
        "title": "VibeCheck - 나를 찾는 트렌디한 심리테스트",
        "alt": "VibeCheck 배너"
    },
    {
        "url": "https://irumlab.com",
        "img": "https://irumlab.com/banner_link_234x60.png",
        "title": "이룸랩 - 무료 셀프 작명, 영어 닉네임, 브랜드 네이밍",
        "alt": "이룸랩 배너"
    },
    {
        "url": "https://nutrimatch.kr",
        "img": "https://nutrimatch.kr/banner_link_234x60.png",
        "title": "Nutri-Match - 나만의 영양제 궁합 & 저속노화 분석기",
        "alt": "내 몸이 진짜 원하는 영양제는? Nutri-Match 분석 결과 보기"
    },
    {
        "url": "https://moneymatch.kr",
        "img": "https://moneymatch.kr/banner_link_234x60.png",
        "title": "Money Match - AI 실시간 금융 뉴스 & 지원금 매칭",
        "alt": "놓치면 손해 보는 정부지원금, 3초 만에 찾기 - Money Match"
    },
    {
        "url": "https://dream645.kr",
        "img": "https://dream645.kr/banner_234x60.png",
        "title": "꿈풀이 로또 - 꿈이 현실이 되는 행운의 번호",
        "alt": "꿈풀이 로또 배너"
    },
    {
        "url": "https://sonpyeong.kr",
        "img": "https://sonpyeong.kr/banner-234x60.png",
        "title": "손평마스터 - 손해평가사 합격의 파트너",
        "alt": "손평마스터 - 손해평가사 합격의 파트너"
    }
]

def get_random_banners(count=3):
    """Returns a random selection of banners."""
    return random.sample(BANNERS, min(len(BANNERS), count))

def translate_text(text, target_lang='ko'):
    """Translates text to target language."""
    try:
        if not text:
            return ""
        translator = GoogleTranslator(source='auto', target=target_lang)
        return translator.translate(text)
    except Exception as e:
        return text

def get_index_data(ticker_symbol):
    """Fetches index data for major indices.
    
    Uses period='5d' with dropna() to avoid NaN close prices that occur
    when the current trading session is still open or data is not yet settled.
    """
    try:
        ticker = yf.Ticker(ticker_symbol)
        history = ticker.history(period="5d")
        if history is None or history.empty:
            return None, None, None

        # Drop rows where Close is NaN (can happen during active trading sessions)
        close = history['Close'].dropna()
        if close.empty:
            return None, None, None

        current_price = float(close.iloc[-1])
        prev_price = float(close.iloc[-2]) if len(close) > 1 else current_price
        change = current_price - prev_price
        change_pct = (change / prev_price * 100) if prev_price != 0 else 0

        return current_price, change, change_pct
    except Exception as e:
        return None, None, None

# Korean stock name → ticker mapping
KOREAN_STOCK_MAP = {
    # 대형주
    '삼성전자': '005930.KS', '삼성': '005930.KS',
    'sk하이닉스': '000660.KS', 'SK하이닉스': '000660.KS', '하이닉스': '000660.KS',
    'naver': '035420.KS', 'NAVER': '035420.KS', '네이버': '035420.KS',
    'lg화학': '051910.KS', 'LG화학': '051910.KS',
    '삼성sdi': '006400.KS', '삼성SDI': '006400.KS',
    '카카오': '035720.KS',
    '삼성바이오로직스': '207940.KS', '삼성바이오': '207940.KS',
    '삼성물산': '028260.KS',
    '현대차': '005380.KS', '현대자동차': '005380.KS',
    'kb금융': '105560.KS', 'KB금융': '105560.KS',
    '셀트리온': '068270.KS',
    'lg에너지솔루션': '373220.KS', 'LG에너지솔루션': '373220.KS',
    '기아': '000270.KS', '기아차': '000270.KS',
    '삼성생명': '032830.KS',
    '현대모비스': '012330.KS',
    '포스코홀딩스': '005490.KS', '포스코': '005490.KS',
    'sk이노베이션': '096770.KS', 'SK이노베이션': '096770.KS',
    '신한지주': '055550.KS',
    '한국전력': '015760.KS',
    'sk텔레콤': '017670.KS', 'SKT': '017670.KS',
    'lg전자': '066570.KS', 'LG전자': '066570.KS',
    '두산에너빌리티': '034020.KS',
    '하나금융지주': '086790.KS',
    'kt': '030200.KS', 'KT': '030200.KS',
    '우리금융지주': '316140.KS',
    '카카오뱅크': '323410.KS',
    'sk': '034730.KS', 'SK': '034730.KS',
    'lg': '003550.KS', 'LG': '003550.KS',
    '롯데케미칼': '011170.KS',
    '삼성화재': '000810.KS',
    '현대건설': '000720.KS',
    'cj제일제당': '097950.KS', 'CJ제일제당': '097950.KS',
    # 코스닥
    '에코프로비엠': '247540.KQ', '에코프로': '086520.KQ',
    '펄어비스': '263750.KQ',
    '카카오게임즈': '293490.KQ',
    '셀트리온헬스케어': '091990.KQ',
    '알테오젠': '196170.KQ',
    'hlo': '900140.KQ',
}

def resolve_ticker(query):
    """Resolves stock name (Korean/English) to ticker symbol."""
    if not query:
        return query

    is_korean = any('\uAC00' <= c <= '\uD7A3' for c in query)

    if is_korean:
        # Exact match (case-insensitive)
        lower_query = query.lower()
        for name, ticker in KOREAN_STOCK_MAP.items():
            if name.lower() == lower_query:
                return ticker
        # Partial match
        for name, ticker in KOREAN_STOCK_MAP.items():
            if lower_query in name.lower() or name.lower() in lower_query:
                return ticker
        # yfinance search fallback
        try:
            search = yf.Search(query, news_count=0, max_results=1)
            quotes = search.quotes
            if quotes:
                return quotes[0].get('symbol', query)
        except Exception:
            pass
        return query

    # English input: detect if it already looks like a ticker symbol
    upper = query.upper()
    looks_like_ticker = (
        ' ' not in query and           # no spaces
        query == upper and             # already all-caps (AAPL, INTC, 005930.KS)
        len(query) <= 7                # tickers are short
    )
    if looks_like_ticker:
        return upper

    # Company name (mixed case or has spaces) → search
    try:
        search = yf.Search(query, news_count=0, max_results=1)
        quotes = search.quotes
        if quotes:
            return quotes[0].get('symbol', upper)
    except Exception:
        pass

    return upper


def get_stock_data(ticker_symbol):
    """Fetches stock history and info."""
    try:
        ticker = yf.Ticker(ticker_symbol)
        history = ticker.history(period="1y")
        info = ticker.info
        return history, info
    except Exception as e:
        return None, None

def get_naver_news(ticker_code):
    """Crawls news from Naver Finance for Korean stocks."""
    try:
        # Remove suffix (e.g. 005930.KS -> 005930)
        code = ticker_code.split('.')[0]
        url = f"https://finance.naver.com/item/news_news.naver?code={code}&page=1"
        
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
            'Referer': f'https://finance.naver.com/item/main.naver?code={code}'
        }
        
        response = requests.get(url, headers=headers)
        # response.encoding = 'euc-kr' # Naver usually uses euc-kr but sometimes it varies
        
        soup = BeautifulSoup(response.text, 'html.parser')
        
        news_items = []
        
        # Select news tables (titles usually in 'title' class or link)
        # Check if we got anything
        articles = soup.select('td.title > a')
        if not articles:
             # Try fallback structure or logging
             print(f"No articles found for {code}. Status: {response.status_code}")

        providers = soup.select('td.info') # Press name
        
        for i, article in enumerate(articles):
            if i >= 10: # Limit to 10 items
                break
                
            title = article.get_text().strip()
            link = "https://finance.naver.com" + article['href']
            
            # Provider parsing might not align perfectly with select list if structure varies,
            # but usually it's parallel.
            provider = "Naver Finance"
            if i < len(providers):
                provider = providers[i].get_text().strip()
            
            news_items.append({
                'title': title,
                'link': link,
                'publisher': provider
            })
            
        return news_items
        
    except Exception as e:
        print(f"Naver News Error: {e}")
        return []

def get_news(ticker_symbol):
    """Fetches news for a given ticker."""
    
    # Check if Korean stock
    if ticker_symbol.endswith('.KS') or ticker_symbol.endswith('.KQ'):
        return get_naver_news(ticker_symbol)

    try:
        ticker = yf.Ticker(ticker_symbol)
        news = ticker.news
        
        if not news:
            return []
        
        # Handle new yfinance news structure
        processed_news = []
        for item in news:
            try:
                title = None
                link = None
                publisher = 'Unknown'
                
                # Try to extract title from various possible locations
                if 'title' in item:
                    title = item['title']
                elif 'content' in item and isinstance(item['content'], dict):
                    title = item['content'].get('title')
                
                # Try to extract link from various possible locations
                if 'link' in item:
                    link = item['link']
                elif 'url' in item:
                    link = item['url']
                elif 'content' in item and isinstance(item['content'], dict):
                    if 'clickThroughUrl' in item['content']:
                        if isinstance(item['content']['clickThroughUrl'], dict):
                            link = item['content']['clickThroughUrl'].get('url')
                        elif isinstance(item['content']['clickThroughUrl'], str):
                            link = item['content']['clickThroughUrl']
                
                # Try to extract publisher from various possible locations
                if 'publisher' in item:
                    if isinstance(item['publisher'], dict):
                        publisher = item['publisher'].get('displayName', 'Unknown')
                    elif isinstance(item['publisher'], str):
                        publisher = item['publisher']
                elif 'provider' in item:
                    if isinstance(item['provider'], dict):
                        publisher = item['provider'].get('displayName', 'Unknown')
                    elif isinstance(item['provider'], str):
                        publisher = item['provider']
                elif 'content' in item and isinstance(item['content'], dict):
                    if 'provider' in item['content']:
                        if isinstance(item['content']['provider'], dict):
                            publisher = item['content']['provider'].get('displayName', 'Unknown')
                        elif isinstance(item['content']['provider'], str):
                            publisher = item['content']['provider']
                
                # Only add if we have at least a title
                if title:
                    processed_news.append({
                        'title': title,
                        'link': link or '#',
                        'publisher': publisher
                    })
            except Exception as e:
                # Skip items that can't be processed
                continue
                
        return processed_news
    except Exception as e:
        # Return empty list on any error
        return []

def calculate_metrics(df):
    """Calculates technical indicators."""
    if df is None or df.empty:
        return None
    
    # Work on a copy to avoid modifying the original dataframe
    df = df.copy()
    
    # Ensure column names are lowercase
    df.columns = [c.lower() for c in df.columns]
    
    # SMA
    df['sma_20'] = df['close'].rolling(window=20).mean()
    df['sma_50'] = df['close'].rolling(window=50).mean()
    
    # RSI (14)
    delta = df['close'].diff()
    gain = (delta.where(delta > 0, 0)).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.where(delta < 0, 0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss
    df['rsi_14'] = 100 - (100 / (1 + rs))
    
    # MACD
    exp12 = df['close'].ewm(span=12, adjust=False).mean()
    exp26 = df['close'].ewm(span=26, adjust=False).mean()
    macd = exp12 - exp26
    signal = macd.ewm(span=9, adjust=False).mean()
    
    df['macds'] = macd
    
    return df

def analyze_sentiment(news_items):
    """Analyzes sentiment of news headlines."""
    if not news_items or len(news_items) == 0:
        return 0.0, []
    
    try:
        analyzer = SentimentIntensityAnalyzer()
        sentiments = []
        
        for item in news_items:
            try:
                title = item.get('title', '')
                if not title or not title.strip():
                    continue
                
                # Setup Translator
                # Check if text is likely Korean (simple heuristic)
                is_korean = any(ord(char) >= 0xAC00 and ord(char) <= 0xD7A3 for char in title)
                
                text_to_analyze = title
                if is_korean:
                    try:
                        # Translate to English for VADER
                        translator = GoogleTranslator(source='auto', target='en')
                        text_to_analyze = translator.translate(title)
                    except:
                        pass # Fallback to original text if translation fails
                    
                score = analyzer.polarity_scores(text_to_analyze)
                sentiments.append({
                    'title': title, # Keep original title for display
                    'link': item.get('link', '#'),
                    'publisher': item.get('publisher', 'Unknown'),
                    'compound': score['compound'],
                    'pos': score['pos'],
                    'neu': score['neu'],
                    'neg': score['neg']
                })
            except Exception as e:
                # Skip items that can't be analyzed
                continue
        
        if not sentiments:
            return 0.0, []
            
        avg_sentiment = sum(s['compound'] for s in sentiments) / len(sentiments)
        return avg_sentiment, sentiments
    except Exception as e:
        return 0.0, []

def generate_advice(metrics_df, sentiment_score):
    """Generates investment advice based on technicals and sentiment."""
    import math

    if metrics_df is None or metrics_df.empty:
        return "데이터 부족으로 조언을 생성할 수 없습니다.", []

    last_row = metrics_df.iloc[-1]
    price = last_row['close']
    rsi = last_row['rsi_14']
    macd = last_row['macds']
    sma20 = last_row['sma_20']
    sma50 = last_row['sma_50']

    # NaN defense: if core values are NaN, return Hold
    if any(math.isnan(v) if isinstance(v, float) else False
           for v in [price, rsi, macd, sma20]):
        return "보류 (Hold) ✋", ["⚠️ 일부 기술적 지표 데이터가 부족하여 정확한 분석이 어렵습니다."]

    advice = []
    score = 0

    # Technical Analysis — RSI
    if rsi < 30:
        advice.append("📉 RSI가 30 미만으로 과매도 구간입니다. 반등 가능성이 있습니다.")
        score += 1.5
    elif rsi < 40:
        advice.append("📉 RSI가 40 미만으로 약세 구간입니다.")
        score += 0.5
    elif rsi > 70:
        advice.append("📈 RSI가 70 초과로 과매수 구간입니다. 조정 가능성이 있습니다.")
        score -= 1.5
    elif rsi > 60:
        advice.append("📈 RSI가 60 이상으로 강세 구간입니다.")
        score += 0.5

    # MACD
    if macd > 0:
        advice.append("📊 MACD가 상승 추세를 보이고 있습니다.")
        score += 0.5
    else:
        advice.append("📊 MACD가 하락 추세를 보이고 있습니다.")
        score -= 0.5

    # Price vs SMA20
    if price > sma20:
        advice.append("💹 주가가 20일 이동평균선 위에 있습니다. 단기 상승 추세입니다.")
        score += 0.5
    else:
        advice.append("💹 주가가 20일 이동평균선 아래에 있습니다. 단기 하락 추세입니다.")
        score -= 0.5

    # Price vs SMA50 (장기 추세)
    if not (isinstance(sma50, float) and math.isnan(sma50)):
        if price > sma50:
            advice.append("📈 주가가 50일 이동평균선 위로 장기 상승 추세입니다.")
            score += 0.5
        else:
            advice.append("📉 주가가 50일 이동평균선 아래로 장기 하락 추세입니다.")
            score -= 0.5

    # Sentiment Analysis
    if sentiment_score > 0.15:
        advice.append("📰 뉴스 감성 분석 결과 매우 긍정적입니다.")
        score += 1.5
    elif sentiment_score > 0.05:
        advice.append("📰 뉴스 감성 분석 결과 긍정적입니다.")
        score += 1
    elif sentiment_score < -0.15:
        advice.append("📰 뉴스 감성 분석 결과 매우 부정적입니다.")
        score -= 1.5
    elif sentiment_score < -0.05:
        advice.append("📰 뉴스 감성 분석 결과 부정적입니다.")
        score -= 1
    else:
        advice.append("📰 뉴스 감성 분석 결과 중립적입니다.")

    # Final Verdict — symmetric boundaries
    if score >= 2.5:
        verdict = "강력 매수 (Strong Buy) 🚀"
    elif score >= 1.0:
        verdict = "매수 (Buy) ✅"
    elif score >= -1.0:
        verdict = "보류 (Hold) ✋"
    elif score >= -2.5:
        verdict = "매도 (Sell) ❌"
    else:
        verdict = "강력 매도 (Strong Sell) 📉"

    return verdict, advice

def format_market_cap(value, ticker):
    """Formats market cap to readable string (e.g. 100조, $2B)."""
    if not value:
        return "N/A"
    
    try:
        value = float(value)
    except:
        return str(value)

    is_krw = ticker.endswith('.KS') or ticker.endswith('.KQ')
    currency = "₩" if is_krw else "$"
    
    if is_krw:
        # Korean Won (Unit: Jo, Eok)
        if value >= 1000000000000: # 1 Jo
            return f"{currency}{value/1000000000000:.2f}조"
        elif value >= 100000000: # 1 Eok
            return f"{currency}{value/100000000:.0f}억"
        else:
            return f"{currency}{value:,.0f}"
    else:
        # USD (Unit: T, B, M)
        if value >= 1000000000000: # Trillion
            return f"{currency}{value/1000000000000:.2f}T"
        elif value >= 1000000000: # Billion
            return f"{currency}{value/1000000000:.2f}B"
        elif value >= 1000000: # Million
            return f"{currency}{value/1000000:.2f}M"
        else:
             return f"{currency}{value:,.0f}"

def format_price_short(value, ticker):
    """Formats price to be short (e.g. 1.5만, $150)."""
    if not value:
        return "N/A"
    
    try:
        value = float(value)
    except:
        return str(value)

    is_krw = ticker.endswith('.KS') or ticker.endswith('.KQ')
    currency = "₩" if is_krw else "$"
    
    if is_krw:
        # Korean Won (Shorten >= 10,000)
        if value >= 10000: 
            # Example: 15300 -> 15,300
            return f"{value:,.0f}"
        else:
            return f"{value:,.0f}"
    else:
        # USD (Standard 2 decimals)
        return f"{currency}{value:,.2f}"


# --- Caching Logic (TTL 5 mins) ---
import time
from functools import wraps

CACHE_TTL = 300  # 5 minutes
_memory_cache = {}

def ttl_cache(func):
    """Simple in-memory cache with time-to-live."""
    @wraps(func)
    def wrapper(*args, **kwargs):
        # Helper to make args hashable (convert lists to tuples)
        def make_hashable(value):
            if isinstance(value, list):
                return tuple(make_hashable(v) for v in value)
            if isinstance(value, dict):
                return tuple(sorted((k, make_hashable(v)) for k, v in value.items()))
            return value

        # Create a key based on function name and hashable arguments
        hashable_args = tuple(make_hashable(a) for a in args)
        hashable_kwargs = tuple(sorted((k, make_hashable(v)) for k, v in kwargs.items()))
        
        key = (func.__name__, hashable_args, hashable_kwargs)
        
        current_time = time.time()
        
        # Check cache
        if key in _memory_cache:
            result, timestamp = _memory_cache[key]
            if current_time - timestamp < CACHE_TTL:
                return result
        
        # Call function
        result = func(*args, **kwargs)
        
        # Save to cache
        _memory_cache[key] = (result, current_time)
        return result
    return wrapper

# --- New Features: Sector & Sentiment Analysis ---

import praw
import logging
import warnings
logging.getLogger("praw").setLevel(logging.ERROR)
logging.getLogger("prawcore").setLevel(logging.ERROR)
warnings.filterwarnings("ignore", message=".*asynchronous environment.*")

# Reddit API Credentials (User Provided)
REDDIT_CLIENT_ID = os.getenv("REDDIT_CLIENT_ID")
REDDIT_CLIENT_SECRET = os.getenv("REDDIT_CLIENT_SECRET")
REDDIT_USER_AGENT = "android:shj_app:v1.0.0 (by /u/shj)" 

@ttl_cache
def get_sector_performance():
    """Calculates 1-month Relative Strength (RS) vs SPY."""
    # Sector ETFs
    sectors = {
        "XLK": "Technology",
        "XLF": "Financials",
        "XLV": "Healthcare",
        "XLE": "Energy",
        "XLY": "Consumer Disc.",
        "XLP": "Consumer Staples",
        "XLI": "Industrials",
        "XLB": "Materials",
        "XLU": "Utilities",
        "XLRE": "Real Estate",
        "IYZ": "Telecom" # Proxy
    }
    
    performance_data = []
    
    try:
        # Fetch SPY first for baseline
        spy = yf.Ticker("SPY")
        spy_hist = spy.history(period="3mo")
        if spy_hist.empty or len(spy_hist) < 20:
            return []

        # Drop NaN rows (last row may be NaN during active trading sessions)
        spy_close = spy_hist['Close'].dropna()
        if len(spy_close) < 20:
            return []
        spy_1m_return = (float(spy_close.iloc[-1]) / float(spy_close.iloc[-20]) - 1) * 100
        spy_3m_return = (float(spy_close.iloc[-1]) / float(spy_close.iloc[0]) - 1) * 100

        # Fetch Sector Data
        tickers = list(sectors.keys())
        raw = yf.download(" ".join(tickers), period="3mo", progress=False, auto_adjust=True)
        if raw.empty:
            return []

        # Normalize MultiIndex: yfinance 0.2.54+ returns MultiIndex columns
        if isinstance(raw.columns, pd.MultiIndex):
            data = raw['Close']
        else:
            data = raw[['Close']] if 'Close' in raw.columns else raw

        for ticker, name in sectors.items():
            if ticker not in data:
                continue

            # Drop NaN rows before accessing values
            series = data[ticker].dropna()
            if len(series) < 20:
                continue

            curr = float(series.iloc[-1])
            prev_1m = float(series.iloc[-20])
            prev_3m = float(series.iloc[0])

            pct_1m = (curr / prev_1m - 1) * 100
            pct_3m = (curr / prev_3m - 1) * 100

            # Relative Strength (RS) vs SPY
            rs_1m = pct_1m - spy_1m_return

            performance_data.append({
                'ticker': ticker,
                'name': name,
                'return_1m': pct_1m,
                'return_3m': pct_3m,
                'rs_1m': rs_1m,
                'current_price': curr
            })

        # Sort by 1M RS
        performance_data.sort(key=lambda x: x['rs_1m'], reverse=True)

    except Exception as e:
        print(f"Sector Performance Error: {e}")

    return performance_data

def get_cycle_recommendation(cycle_type):
    """Returns recommended sectors based on economic cycle."""
    # Simple mapping logic
    recommendations = {
        "rate_cut": {
            "title": "금리 인하기 (Rate Cut)",
            "desc": "유동성이 공급되며 성장주와 소비재가 유리합니다.",
            "bullish": ["XLK (테크)", "XLY (임의소비재)", "XLRE (부동산)"],
            "bearish": ["XLF (금융)"]
        },
        "rate_hike": {
            "title": "금리 인상기 (Rate Hike)",
            "desc": "은행의 이자 마진이 증가하여 금융주가 유리합니다.",
            "bullish": ["XLF (금융)", "XLI (산업재)"],
            "bearish": ["XLK (테크)", "XLRE (부동산)"]
        },
        "inflation": {
            "title": "인플레이션 (Inflation)",
            "desc": "물가 상승을 가격에 전가할 수 있는 원자재 관련주가 유리합니다.",
            "bullish": ["XLE (에너지)", "XLB (소재)", "GLD (금)"],
            "bearish": ["XLY (임의소비재)"]
        },
        "recession": {
            "title": "경기 침체 (Recession)",
            "desc": "경기가 나빠져도 소비를 줄이기 힘든 필수 소비재가 방어적입니다.",
            "bullish": ["XLP (필수소비재)", "XLV (헬스케어)", "XLU (유틸리티)"],
            "bearish": ["XLI (산업재)", "XLE (에너지)"]
        },
        "recovery": {
            "title": "경기 회복 (Recovery)",
            "desc": "경기가 바닥을 찍고 올라올 때 민감하게 반응하는 섹터입니다.",
            "bullish": ["IWM (중소형주)", "XLI (산업재)", "XLY (임의소비재)"],
            "bearish": ["XLU (유틸리티)"]
        }
    }
    return recommendations.get(cycle_type, recommendations['rate_cut'])

def get_reddit_sentiment(ticker):
    """Fetches Reddit posts and calculates sentiment."""
    if not REDDIT_CLIENT_ID or not REDDIT_CLIENT_SECRET:
        # Reddit API 자격증명이 없으면 크래시 없이 조용히 건너뛴다.
        return 0, []
    posts = []
    avg_score = 0
    
    try:
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            reddit = praw.Reddit(
                client_id=REDDIT_CLIENT_ID,
                client_secret=REDDIT_CLIENT_SECRET,
                user_agent=REDDIT_USER_AGENT
            )
            
            # Search specifically in WSB and Stocks
            query = f"{ticker}"
            # Fetch top recent posts
            subreddit = reddit.subreddit("wallstreetbets+stocks+investing")
            search_results = subreddit.search(query, sort='new', time_filter='month', limit=10)
            
            analyzer = SentimentIntensityAnalyzer()
            scores = []
            
            for post in search_results:
                # Simple filter to ensure ticker is actually relevant (basic)
                if ticker not in post.title.upper() and ticker not in post.selftext.upper():
                    continue
                    
                vs = analyzer.polarity_scores(post.title)
                
                posts.append({
                    'title': post.title,
                    'url': post.url,
                    'score': post.score, # Upvotes
                    'sentiment': vs['compound'],
                    'created': datetime.fromtimestamp(post.created_utc).strftime('%Y-%m-%d')
                })
                scores.append(vs['compound'])
                
                if len(posts) >= 5:
                    break
                    
            if scores:
                avg_score = sum(scores) / len(scores)
            
    except Exception as e:
        # PRAW often throws "Redirect to /" on invalid auth/IP blocking.
        # Suppress the log if it's that specific error to avoid Vercel log spam.
        if "Redirect to /" not in str(e):
            print(f"Reddit API Error for {ticker}: {e}")
        return 0, []
        
    return avg_score, posts

@ttl_cache
def get_meme_candidates():
    """
    Identifies meme stock candidates based on:
    1. High Volatility (ATR/Price)
    2. Volume Spike (Vol / AvgVol)
    3. Reddit Sentiment & mentions
    """
    candidates = ["CVNA", "UPST", "GME", "AMC", "PLTR", "SOFI", "MARA", "COIN", "TSLA", "NVDA"]
    results = []
    
    try:
        data = yf.download(" ".join(candidates), period="5d", progress=False, auto_adjust=True)
        if data.empty:
            return []
            
        # Handle MultiIndex: yfinance 0.2.54+ returns MultiIndex columns
        if isinstance(data.columns, pd.MultiIndex):
            close = data['Close']
            volume = data['Volume']
        else:
            close = data[['Close']] if 'Close' in data.columns else data
            volume = data[['Volume']] if 'Volume' in data.columns else data
        
        for ticker in candidates:
            if ticker not in close:
                continue
            
            series = close[ticker]
            vol_series = volume[ticker] if 'Volume' in data.columns or isinstance(data.columns, pd.MultiIndex) else None
            
            if len(series) < 2 or (vol_series is not None and len(vol_series) < 2):
                continue
                
            # 1. Volatility (Range)
            high_price = series.max()
            low_price = series.min()
            volatility = (high_price - low_price) / low_price * 100
            
            # 2. Volume Spike
            if vol_series is not None and not vol_series.empty:
                avg_vol = vol_series.mean()
                curr_vol = vol_series.iloc[-1]
                vol_ratio = curr_vol / avg_vol if avg_vol > 0 else 1
            else:
                vol_ratio = 1
            
            # 3. Recent Performance
            start_price = series.iloc[0]
            end_price = series.iloc[-1]
            pct_change = (end_price - start_price) / start_price * 100
            
            sentiment_score, _ = get_reddit_sentiment(ticker)
            
            # Score algorithm
            meme_score = (volatility * 0.5) + (vol_ratio * 10) + (abs(pct_change) * 0.5)
            
            results.append({
                'ticker': ticker,
                'price': end_price,
                'change_pct': pct_change,
                'volatility': volatility,
                'volume_ratio': vol_ratio,
                'meme_score': meme_score,
                'reddit_sentiment': sentiment_score
            })
            
        # Sort by Meme Score
        results.sort(key=lambda x: x['meme_score'], reverse=True)
            
    except Exception as e:
        print(f"Meme Candidate Error: {e}")
        
    return results

@ttl_cache
def get_sector_history_data():
    """Fetches history for sector trend chart."""
    sectors = ["XLK", "XLF", "XLV", "XLE", "XLY", "XLP", "XLI", "XLB", "XLU", "XLRE"]
    data_points = {}
    
    try:
        # Fetch all + SPY
        tickers = sectors + ["SPY"]
        raw2 = yf.download(" ".join(tickers), period="3mo", progress=False, auto_adjust=True)
        if raw2.empty:
            return {}
            
        hist = raw2['Close'] if isinstance(raw2.columns, pd.MultiIndex) else (raw2[['Close']] if 'Close' in raw2.columns else raw2)
        
        # Calculate % Change from start based on RS
        # RS = Sector % Change - SPY % Change
        if 'SPY' not in hist or len(hist['SPY']) < 2:
            return {}
            
        spy_pct = (hist['SPY'] / hist['SPY'].iloc[0] - 1) * 100
        
        df_rs = pd.DataFrame(index=hist.index)
        
        for s in sectors:
            if s in hist and len(hist[s]) >= 2:
                s_pct = (hist[s] / hist[s].iloc[0] - 1) * 100
                df_rs[s] = s_pct - spy_pct
                
        # Downsample for chart (every 3rd day roughly) to reduce payload
        df_rs = df_rs.iloc[::2] 
        
        # Convert to simple Dict structure for frontend: { 'XLK': [{date, val}, ...], ... }
        for col in df_rs.columns:
            points = []
            for date, val in df_rs[col].items():
                points.append({
                    'x': date.strftime('%Y-%m-%d'),
                    'y': val
                })
            data_points[col] = points
            
    except Exception as e:
        print(f"Sector History Error: {e}")
        
    return data_points

@ttl_cache
def get_sector_top_stocks(cycle_bullish_sectors):
    """
    Returns top performing stocks within the recommended sectors.
    Hardcoded constituents for major sectors.
    """
    constituents = {
        "XLK": ["AAPL", "MSFT", "NVDA", "AVGO", "ADBE"],
        "XLF": ["JPM", "V", "MA", "BAC", "WFC"],
        "XLV": ["LLY", "UNH", "JNJ", "MRK", "ABBV"],
        "XLE": ["XOM", "CVX", "COP", "SLB", "EOG"],
        "XLY": ["AMZN", "TSLA", "HD", "MCD", "NKE"],
        "XLP": ["PG", "COST", "PEP", "KO", "WMT"],
        "XLI": ["GE", "CAT", "UNP", "HON", "BA"],
        "XLB": ["LIN", "SHW", "FCX", "APD", "NEM"],
        "XLU": ["NEE", "SO", "DUK", "CEG", "AEP"],
        "XLRE": ["PLD", "AMT", "EQIX", "PSA", "O"],
        "IWM": ["MSTR", "SMCI", "CAR", "CROX", "ELF"], # Random midcaps
        "GLD": ["NEM", "GOLD", "RGLD", "AEM", "KGC"] # Miners as proxy
    }
    
    top_picks = []
    
    # Identify target ETFs from the strings "XLK (Tech)" -> "XLK"
    targets = []
    for s_str in cycle_bullish_sectors:
        code = s_str.split(' ')[0]
        targets.append(code)
        
    # Gather candidates
    candidates = []
    for t in targets:
        candidates.extend(constituents.get(t, []))
        
    # Fetch data
    if not candidates:
        return []
        
    try:
        # Use period='5d' so we have enough data even if last row is NaN
        raw3 = yf.download(" ".join(candidates), period="5d", progress=False, auto_adjust=True)
        if raw3.empty:
            return []

        data = raw3['Close'] if isinstance(raw3.columns, pd.MultiIndex) else (raw3[['Close']] if 'Close' in raw3.columns else raw3)
        for ticker in candidates:
            if ticker not in data:
                continue

            # Drop NaN rows (last row may be NaN during active trading sessions)
            series = data[ticker].dropna()
            if len(series) < 2:
                continue

            curr_price = float(series.iloc[-1])
            prev_price = float(series.iloc[-2])
            change_pct = (curr_price / prev_price - 1) * 100

            top_picks.append({
                'ticker': ticker,
                'price': curr_price,
                'change_pct': change_pct,
                'sector': next((k for k, v in constituents.items() if ticker in v), "Unknown")
            })

        # Sort by best performance today
        top_picks.sort(key=lambda x: x['change_pct'], reverse=True)
        return top_picks[:6]  # Top 6

    except Exception as e:
        print(f"Top Stocks Error: {e}")
        return []

def get_keywords(text_list):
    """Extracts top keywords from a list of titles."""
    from collections import Counter
    import re
    
    words = []
    stopwords = ["THE", "AND", "TO", "OF", "A", "IN", "IS", "FOR", "ON", "WITH", "IT"]
    
    for text in text_list:
        # Clean
        clean = re.sub(r'[^a-zA-Z\s]', '', text).upper()
        tokens = clean.split()
        for t in tokens:
            if len(t) > 2 and t not in stopwords:
                words.append(t)
                
    count = Counter(words)
    return count.most_common(15)

