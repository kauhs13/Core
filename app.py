from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel
from fastapi.middleware.cors import CORSMiddleware
import yfinance as yf
import urllib.request
import urllib.parse
import json
import os
from datetime import datetime

# Initialize the FastAPI app - Configured as an Export-Ready Web App
app = FastAPI(
    title="Core Engine - Stock Analysis Web App",
    description="Live stock market data, advanced technicals, and fundamental news API.",
    version="1.0.0"
)

# Enable CORS for frontend communication
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], # For production, restrict this to your specific frontend domains
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Define the expected input from the user
class MarketDataRequest(BaseModel):
    scrip: str

@app.get("/")
async def root():
    """
    Root endpoint for production health checks.
    Confirms the Web App backend is live and ready.
    """
    return {
        "status": "Online",
        "message": "Core Engine API is running. Ready for production deployment.",
        "endpoints": ["/search", "/fetch_market_data"]
    }

@app.get("/search")
async def search_scrip(q: str = Query(..., min_length=1)):
    """
    Acts as a server-side proxy to fetch autocomplete suggestions 
    from Yahoo Finance, avoiding browser CORS/proxy issues.
    """
    encoded_q = urllib.parse.quote(q)
    url = f"https://query2.finance.yahoo.com/v1/finance/search?q={encoded_q}&quotesCount=8&newsCount=0"
    
    # Modern browser User-Agent to bypass Yahoo Finance blocks
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36'}
    req = urllib.request.Request(url, headers=headers)
    
    try:
        with urllib.request.urlopen(req) as response:
            data = json.loads(response.read().decode())
            return {"quotes": data.get("quotes", [])}
    except Exception as e:
        print(f"Search backend error: {e}")
        return {"quotes": []}

@app.post("/fetch_market_data")
async def fetch_market_data(req: MarketDataRequest):
    """
    Fetches real-time market data, fundamentals, 6-month chart history, news, and actions.
    """
    try:
        ticker = yf.Ticker(req.scrip)
        
        # Fetch 6-month historical data for the chart (Daily intervals)
        hist = ticker.history(period="6mo", interval="1d")
        
        if hist.empty:
            raise HTTPException(status_code=404, detail=f"Stock scrip '{req.scrip}' not found or delisted.")

        prices = hist['Close'].tolist()
        labels = [d.strftime('%b %d') for d in hist.index]

        info = ticker.info
        
        current_price = info.get('currentPrice', info.get('regularMarketPrice', prices[-1] if prices else 0))
        prev_close = info.get('previousClose', prices[-2] if len(prices) > 1 else current_price)
        
        change_abs = current_price - prev_close
        change_pct = (change_abs / prev_close * 100) if prev_close else 0

        # --- Extract Shareholding Pattern ---
        insiders = info.get('heldPercentInsiders', 0) or 0
        institutions = info.get('heldPercentInstitutions', 0) or 0
        promoter_pct = round(insiders * 100, 2)
        inst_pct = round(institutions * 100, 2)
        public_pct = round(100 - promoter_pct - inst_pct, 2)
        
        shareholding = None
        if promoter_pct > 0 or inst_pct > 0:
            shareholding = {
                "promoter": promoter_pct,
                "institutions": inst_pct,
                "public": public_pct,
                "change": "Data derived from latest public exchange filings."
            }

        # --- Extract Board Actions (Future & Past) ---
        board_actions = []
        
        # 1. Look for upcoming Ex-Dividend Date
        ex_div_timestamp = info.get('exDividendDate')
        if ex_div_timestamp:
            try:
                ex_div_date = datetime.fromtimestamp(ex_div_timestamp)
                # Only show if it's upcoming or very recently passed (within last 30 days)
                if (ex_div_date - datetime.now()).days > -30:
                    board_actions.append({
                        "title": "Upcoming Ex-Dividend",
                        "description": f"Yield: {info.get('dividendYield', 0)*100:.2f}%" if info.get('dividendYield') else "Dividend Record/Ex Date",
                        "date": ex_div_date.strftime('%b %d, %Y')
                    })
            except:
                pass

        # 2. Look for Upcoming Earnings Date (from calendar dictionary)
        try:
            calendar = ticker.calendar
            if calendar and isinstance(calendar, dict) and 'Earnings Date' in calendar:
                earnings_dates = calendar['Earnings Date']
                if earnings_dates:
                    e_date = earnings_dates[0] if isinstance(earnings_dates, list) else earnings_dates
                    board_actions.append({
                        "title": "Upcoming Earnings Release",
                        "description": "Quarterly Financial Results Announcement",
                        "date": e_date.strftime('%b %d, %Y') if hasattr(e_date, 'strftime') else str(e_date)
                    })
        except:
            pass

        # 3. Add Recent Historical Actions (Dividends/Splits)
        try:
            acts = ticker.actions
            if acts is not None and not acts.empty:
                recent_acts = acts.tail(2).iloc[::-1]
                for date, row in recent_acts.iterrows():
                    div = row.get('Dividends', 0)
                    split = row.get('Stock Splits', 0)
                    title_parts = []
                    desc_parts = []
                    if div > 0: 
                        title_parts.append("Dividend Declared")
                        desc_parts.append(f"Value: {div}")
                    if split > 0: 
                        title_parts.append("Stock Split")
                        desc_parts.append(f"Ratio: {split}")
                    
                    if title_parts:
                        date_str = date.strftime('%b %d, %Y')
                        # Don't duplicate the dividend if it was already caught in the ex-div check above
                        if not any(a['date'] == date_str and "Dividend" in a['title'] for a in board_actions):
                            board_actions.append({
                                "title": " & ".join(title_parts),
                                "description": " | ".join(desc_parts),
                                "date": date_str
                            })
        except Exception as e:
            pass

        # Sort actions to put future dates first, then fallback to recent history
        # (This is a simplified approach, relying on the logical insertion order above)

        # --- Extract News (Relevant & Ticker-Specific) ---
        news_data = []
        try:
            # Bypass `yf.Ticker.news` bug by querying the Yahoo API directly with the exact ticker symbol
            encoded_scrip = urllib.parse.quote(req.scrip)
            news_url = f"https://query2.finance.yahoo.com/v1/finance/search?q={encoded_scrip}&quotesCount=0&newsCount=8"
            
            headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36'}
            news_req = urllib.request.Request(news_url, headers=headers)
            
            with urllib.request.urlopen(news_req) as response:
                search_data = json.loads(response.read().decode())
                raw_news = search_data.get('news', [])

            for n in raw_news:
                title = n.get('title', '')
                if not title or title.lower() == 'market update': 
                    continue 
                    
                pub_time = n.get('providerPublishTime', 0)
                date_str = datetime.fromtimestamp(pub_time).strftime('%b %d, %H:%M') if pub_time else "Recent"
                
                # Try to extract the best description available
                summary = n.get('summary', '') or n.get('description', '') or "Click to read full market report."
                
                news_data.append({
                    "title": title,
                    "description": summary, 
                    "link": n.get('link', '#'),
                    "publisher": n.get('publisher', 'Market Feed'),
                    "time": date_str
                })
                
                if len(news_data) >= 6:
                    break
        except Exception as e:
            print(f"Error fetching news: {e}")

        return {
            "scrip": req.scrip.upper(),
            "name": info.get('shortName', info.get('longName', req.scrip)),
            "exchange": info.get('exchange', 'Market'),
            "currency": info.get('financialCurrency', 'INR' if '.NS' in req.scrip or '.BO' in req.scrip else 'USD'),
            "currentPrice": current_price,
            "changeAbs": change_abs,
            "changePct": change_pct,
            "high52": info.get('fiftyTwoWeekHigh', max(prices) if prices else 0),
            "low52": info.get('fiftyTwoWeekLow', min(prices) if prices else 0),
            "pe": info.get('trailingPE', info.get('forwardPE', None)),
            "mcap": info.get('marketCap', None),
            "chart": {
                "labels": labels,
                "prices": [round(p, 2) for p in prices]
            },
            "shareholding": shareholding,
            "board_actions": board_actions,
            "news": news_data
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Engine Error: {str(e)}")

# Production / Export-Ready Execution Block
if __name__ == "__main__":
    import uvicorn
    # Pulls dynamic PORT from the environment (Required for Render, Heroku, Railway, etc.)
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("app:app", host="0.0.0.0", port=port, reload=True)