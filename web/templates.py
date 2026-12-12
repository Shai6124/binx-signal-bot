HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
    <meta name="theme-color" content="#131722">
    <link rel="manifest" href="/static/manifest.webmanifest">
    <link rel="apple-touch-icon" href="/static/icons/icon-180.png">
    <title>График {symbol} · {tf}</title>
    <script src="/static/lightweight-charts.standalone.production.js"></script>
    <script>
        // Local copy keeps the chart working even if the CDN is blocked.
        if (!window.LightweightCharts) {{
            document.write('<script src="https://unpkg.com/lightweight-charts@4.2.3/dist/lightweight-charts.standalone.production.js"><\\/script>');
        }}
    </script>
    <style>
        body {{ background: #131722; color: #d1d4dc; font-family: Arial, sans-serif; margin: 0; padding: 10px;
               padding-left: max(10px, env(safe-area-inset-left)); padding-right: max(10px, env(safe-area-inset-right));
               padding-bottom: max(10px, env(safe-area-inset-bottom));
               -webkit-tap-highlight-color: transparent; overscroll-behavior-y: contain; }}
        h2 {{ margin: 4px 0 8px; font-size: 18px; }}
        #chart {{ width: 100%; height: 62vh; min-height: 320px; height: 62dvh; }}
        .info {{ background: #1e222d; padding: 12px; border-radius: 8px; margin-top: 10px; line-height: 1.6; font-size: 14px; }}
        .tp {{ color: #26a69a; }} .sl {{ color: #ef5350; }} .entry {{ color: #42a5f5; }}
        .muted {{ color: #787b86; font-size: 12px; }}
        .live {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 0 0 10px; font-size: 13px; color: #b2b5be; }}
        .dot {{ width: 8px; height: 8px; border-radius: 50%; background: #26a69a; box-shadow: 0 0 7px #26a69a; }}
        .dot.off {{ background: #ef5350; box-shadow: none; }}
        .tfbar {{ display: flex; flex-wrap: wrap; gap: 6px; margin: 0 0 10px; }}
        .tfbar button {{ background: #1e222d; color: #b2b5be; border: 1px solid #2a2e39; border-radius: 6px;
                          padding: 6px 12px; font-size: 13px; cursor: pointer; }}
        .tfbar button.active {{ color: #131722; background: #26a69a; border-color: #26a69a; font-weight: bold; }}
        .sessionBadge {{ display: inline-block; background: #1e222d; border: 1px solid #2a2e39; color: #b2b5be;
                         border-radius: 6px; padding: 2px 8px; font-size: 12px; margin-left: 6px; }}
        #sessionTip {{ position: fixed; display: none; background: #1e222d; border: 1px solid #2a2e39; color: #d1d4dc;
                       border-radius: 6px; padding: 4px 10px; font-size: 12px; pointer-events: none; z-index: 10; }}
    </style>
</head>
<body>
    <h2>{symbol} · <span id="tfLabel">{tf}</span><span class="sessionBadge" id="nowSession"></span></h2>
    <div class="live">
        <span id="dot" class="dot"></span>
        <span id="status">LIVE · обновление каждые 5 с</span>
        <span>·</span>
        <span>Последняя: $<b id="lastPrice">{last_price:.6g}</b></span>
    </div>
    <div class="tfbar" id="tfbar">
        <button data-tf="1m">1м</button>
        <button data-tf="5m">5м</button>
        <button data-tf="15m">15м</button>
        <button data-tf="1h">1ч</button>
        <button data-tf="4h">4ч</button>
        <button data-tf="1d">1д</button>
    </div>
    <div id="chart"></div>
    <div id="sessionTip"></div>
    <div class="info">
        <div class="entry">Вход: <b>${entry}</b></div>
        <div class="tp">TP1 ({tp1_pct:.0f}%): ${tp1} &nbsp;|&nbsp; TP2 ({tp2_pct:.0f}%): ${tp2} &nbsp;|&nbsp; TP3 ({tp3_pct:.0f}%): ${tp3}</div>
        <div class="sl">Стоп: ${stop}</div>
        <div class="muted">Сигнал виртуальный. Не является инвестиционной рекомендацией.</div>
    </div>
    <script>
        const symbol = {symbol_js};
        const TZ_OFFSET = -new Date().getTimezoneOffset() * 60;
        const ENTRY_TS = {entry_ts};
        let currentTf = '{tf}';
        const toLocal = (candle) => Object.assign({{}}, candle, {{ time: candle.time + TZ_OFFSET }});
        const candles = {candles}.map(toLocal);
        const levels = {levels};
        const REFRESH_MS = 5000;

        const chart = LightweightCharts.createChart(document.getElementById('chart'), {{
            // autoSize follows the container, so rotating the phone or
            // opening the split-screen keyboard keeps the chart full-width.
            autoSize: true,
            layout: {{ backgroundColor: '#131722', textColor: '#d1d4dc' }},
            grid: {{ vertLines: {{ color: '#2a2e39' }}, horzLines: {{ color: '#2a2e39' }} }},
            rightPriceScale: {{ borderColor: '#2a2e39' }},
            timeScale: {{ borderColor: '#2a2e39', timeVisible: true, secondsVisible: false }},
            crosshair: {{ mode: LightweightCharts.CrosshairMode.Normal }}
        }});

        const candleSeries = chart.addCandlestickSeries({{
            upColor: '#26a69a',
            downColor: '#ef5350',
            borderVisible: false,
            wickUpColor: '#26a69a',
            wickDownColor: '#ef5350'
        }});

        // api.py already returns candles oldest -> newest.  The old code sent
        // them newest -> oldest and lightweight-charts refused to render.
        candleSeries.setData(candles);

        levels.forEach(function (line) {{
            candleSeries.createPriceLine({{
                price: line.price,
                color: line.color,
                lineWidth: 2,
                lineStyle: LightweightCharts.LineStyle.Dashed,
                axisLabelVisible: true,
                title: line.title
            }});
        }});

        // Entry candle marker: the third colour showing WHERE and WHEN the
        // trade was opened.  Hidden when the candle is outside the loaded
        // window (e.g. after switching to a shorter timeframe).
        function applyEntryMarker() {{
            candleSeries.setMarkers([]);
            if (!ENTRY_TS) return;
            const tfSeconds = currentTf === '1m' ? 60
                : currentTf === '5m' ? 300
                : currentTf === '15m' ? 900
                : currentTf === '1h' ? 3600
                : currentTf === '4h' ? 14400 : 86400;
            const bucket = Math.floor((ENTRY_TS + TZ_OFFSET) / tfSeconds) * tfSeconds;
            const inWindow = candles.length
                && bucket >= candles[0].time
                && bucket <= candles[candles.length - 1].time;
            if (!inWindow) return;
            candleSeries.setMarkers([{{
                time: bucket,
                position: 'aboveBar',
                color: '#f0b90b',
                shape: 'arrowDown',
                text: 'ВХОД'
            }}]);
        }}

        chart.timeScale().fitContent();
        applyEntryMarker();

        // ---- Session colour bands (Asia / London / US, UTC hours) ----
        const SESSIONS = [
            {{ name: '🌏 Азия',   from: 0,  to: 7,  color: 'rgba(240,185,11,0.055)' }},
            {{ name: '🇪🇺 Лондон', from: 8,  to: 13, color: 'rgba(66,165,245,0.055)' }},
            {{ name: '🇺🇸 США',   from: 14, to: 20, color: 'rgba(38,166,154,0.07)' }}
        ];
        function utcHour(localTimeSec) {{
            const utc = localTimeSec - TZ_OFFSET;
            return Math.floor(((utc % 86400) + 86400) % 86400 / 3600);
        }}
        function sessionAt(localTimeSec) {{
            const h = utcHour(localTimeSec);
            for (let i = 0; i < SESSIONS.length; i++) {{
                if (h >= SESSIONS[i].from && h <= SESSIONS[i].to) return SESSIONS[i];
            }}
            return null;  // межсессионка 21:00-24:00
        }}
        const sessionSeries = SESSIONS.map(function (sess) {{
            return chart.addAreaSeries({{
                priceScaleId: sess.name,
                lineWidth: 1,
                lineColor: 'rgba(0,0,0,0)',
                topColor: 'rgba(0,0,0,0)',
                bottomColor: sess.color,
                priceLineVisible: false,
                lastValueVisible: false,
                crosshairMarkerVisible: false
            }});
        }});
        function buildSessionBands() {{
            for (let i = 0; i < SESSIONS.length; i++) {{
                const data = candles.map(function (c) {{
                    return sessionAt(c.time) === SESSIONS[i]
                        ? {{ time: c.time, value: 1 }}
                        : {{ time: c.time }};  // разрыв серии вне сессии
                }});
                sessionSeries[i].setData(data);
                chart.priceScale(SESSIONS[i].name).applyOptions({{ visible: false }});
            }}
        }}
        buildSessionBands();

        // Плавающая подпись сессии у курсора.
        const tip = document.getElementById('sessionTip');
        chart.subscribeCrosshairMove(function (param) {{
            if (param.time && param.point) {{
                const sess = sessionAt(param.time);
                const d = new Date(param.time * 1000);
                const hhmm = ('0' + d.getHours()).slice(-2) + ':' + ('0' + d.getMinutes()).slice(-2);
                tip.textContent = sess
                    ? sess.name + ' · ' + hhmm
                    : '🌑 Межсессия · ' + hhmm;
                tip.style.display = 'block';
                tip.style.left = (param.point.x + 16) + 'px';
                tip.style.top = (param.point.y + window.scrollY - 30) + 'px';
            }} else {{
                tip.style.display = 'none';
            }}
        }});

        // Бейдж текущей сессии в шапке.
        function refreshNowSession() {{
            const now = Math.floor(Date.now() / 1000) + TZ_OFFSET;
            const sess = sessionAt(now);
            document.getElementById('nowSession').textContent = sess
                ? 'Сейчас: ' + sess.name
                : 'Сейчас: 🌑 межсессия';
        }}
        refreshNowSession();
        setInterval(refreshNowSession, 30000);

        // Timeframe switcher: reload candles, keep the price levels.
        const tfbar = document.getElementById('tfbar');
        function setActiveTfButton() {{
            tfbar.querySelectorAll('button').forEach(function (btn) {{
                btn.className = btn.dataset.tf === currentTf ? 'active' : '';
            }});
        }}
        setActiveTfButton();
        tfbar.addEventListener('click', async function (event) {{
            const btn = event.target.closest('button');
            if (!btn || btn.dataset.tf === currentTf) return;
            currentTf = btn.dataset.tf;
            document.getElementById('tfLabel').textContent = currentTf;
            setActiveTfButton();
            try {{
                const response = await fetch(
                    '/api/candles/' + encodeURIComponent(symbol) + '?tf=' + currentTf,
                    {{ cache: 'no-store' }}
                );
                if (!response.ok) throw new Error('HTTP ' + response.status);
                const data = await response.json();
                const list = (data.candles || []).map(toLocal);
                if (!list.length) return;
                candles.length = 0;
                list.forEach(function (c) {{ candles.push(c); }});
                candleSeries.setData(candles);
                lastTime = candles[candles.length - 1].time;
                chart.timeScale().fitContent();
                applyEntryMarker();
                buildSessionBands();
                setStatus('ТФ ' + currentTf + ' · загружено', true);
            }} catch (error) {{
                setStatus('ТФ не переключился: ' + error.message, false);
            }}
        }});

        let lastTime = candles.length ? candles[candles.length - 1].time : 0;
        let liveLine = null;
        let refreshing = false;
        const statusEl = document.getElementById('status');
        const dotEl = document.getElementById('dot');
        const lastPriceEl = document.getElementById('lastPrice');

        function formatPrice(value) {{
            const number = Number(value);
            if (!Number.isFinite(number)) return '—';
            return number.toLocaleString('ru-RU', {{ maximumFractionDigits: 8 }});
        }}

        function setStatus(text, ok) {{
            statusEl.textContent = text;
            dotEl.className = ok ? 'dot' : 'dot off';
        }}

        function setLivePrice(price) {{
            const value = Number(price);
            if (!Number.isFinite(value) || value <= 0) return;
            if (liveLine) {{
                liveLine.applyOptions({{ price: value }});
            }} else {{
                liveLine = candleSeries.createPriceLine({{
                    price: value,
                    color: '#f0b90b',
                    lineWidth: 1,
                    lineStyle: LightweightCharts.LineStyle.Dotted,
                    axisLabelVisible: true,
                    title: 'Last'
                }});
            }}
            lastPriceEl.textContent = formatPrice(value);
        }}

        function applyFeed(data) {{
            const list = data && data.candles;
            if (!Array.isArray(list) || list.length === 0) return;

            const tfSeconds = currentTf === '1m' ? 60
                : currentTf === '5m' ? 300
                : currentTf === '15m' ? 900
                : currentTf === '1h' ? 3600
                : currentTf === '4h' ? 14400 : 86400;
            const last = toLocal(list[list.length - 1]);
            if (last.time < lastTime) return;

            if (last.time > lastTime) {{
                if (last.time - lastTime > tfSeconds) {{
                    // The page was in a background tab for a long time.
                    candleSeries.setData(list.map(toLocal));
                }} else {{
                    const previous = toLocal(list[list.length - 2]);
                    if (previous && previous.time >= lastTime) {{
                        candleSeries.update(previous);
                    }}
                    candleSeries.update(last);
                }}
                lastTime = last.time;
            }} else {{
                // Same 5m candle: update its high/low/close.
                candleSeries.update(last);
            }}

            setLivePrice(data.price || last.close);
            setStatus('LIVE · обновлено ' + new Date().toLocaleTimeString('ru-RU'), true);
        }}

        async function refresh() {{
            if (refreshing || document.hidden) return;
            refreshing = true;
            const controller = new AbortController();
            const timeoutId = setTimeout(function () {{ controller.abort(); }}, 8000);
            try {{
                const response = await fetch(
                    '/api/candles/' + encodeURIComponent(symbol) + '?tf=' + currentTf,
                    {{ cache: 'no-store', signal: controller.signal }}
                );
                if (!response.ok) throw new Error('HTTP ' + response.status);
                applyFeed(await response.json());
            }} catch (error) {{
                const reason = error.name === 'AbortError' ? 'таймаут' : error.message;
                setStatus('нет связи · ' + reason, false);
            }} finally {{
                clearTimeout(timeoutId);
                refreshing = false;
            }}
        }}

        setInterval(refresh, REFRESH_MS);
        document.addEventListener('visibilitychange', function () {{
            if (!document.hidden) refresh();
        }});
    </script>
</body>
</html>
"""
