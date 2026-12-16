"""One approved trade asked of the market makers on Paradex's RFQ venue (Paradigm) instead of the book.

Paradex answers every RFQ command (create, execute, delete) with only "queued" over HTTP; what
happened arrives on its private `rfq` websocket channel, matched by the `request_id` the HTTP answer
carried. So each run opens one socket, logs it in with the trading key's JWT, and closes it when the
run ends. The execute needs no signature here: Paradex signs it with the delegated RFQ key it issued
when RFQ was turned on for the account (`setup --rfq`).

The run: create the RFQ committed to our side, follow the makers' quotes as the channel pushes
them, and execute the best one inside the approved per-contract bound: a fill-or-kill at that
maker's own price. The price comes from the pushed quotes, never from `GET /rfqs/{id}/bbo`, whose
best bid and ask are the order book's; the bbo is read only for Paradex's price band. The RFQ is
deleted however the run ends. An execute whose outcome never arrived may have filled, so it is
never sent again. As Butler's server ran it, measured live 2026-11-16.
"""

import base64
import json
import math
import os
import socket
import ssl
import struct
import time
import urllib.parse

import rail
from rail import ParadexError, Unreadable

WS_URL = "wss://ws.api.prod.paradex.trade/v1?sbeSchemaId=1&sbeSchemaVersion=3"
WINDOW_SEC, BAND_SEC, RESULT_SEC, FILL_SEC, DELETE_SEC = 20, 5, 10, 10, 5
FILL_SKEW_MS = 5000
FILL_READS = 10


def _num(v):
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


class Socket:
    """A websocket client, enough for Paradex's JSON-RPC: text frames out (masked), text frames in;
    binary frames (heartbeats, public channels) dropped unread; pings answered."""

    def __init__(self, url, timeout=10):
        parts = urllib.parse.urlsplit(url)
        raw = socket.create_connection((parts.hostname, parts.port or 443), timeout=timeout)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=parts.hostname)
        key = base64.b64encode(os.urandom(16)).decode()
        path = parts.path + ("?" + parts.query if parts.query else "")
        self.sock.sendall(("GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\nUser-Agent: %s\r\n\r\n"
                           % (path, parts.hostname, key, rail.USER_AGENT)).encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise OSError("the RFQ channel closed during the handshake")
            head += chunk
        status, _, rest = head.partition(b"\r\n\r\n")
        if b" 101 " not in status.split(b"\r\n")[0]:
            raise OSError("the RFQ channel refused the connection (%s)" % status.split(b"\r\n")[0].decode(errors="replace"))
        self.buf = rest
        self.open = True
        self.next_id = 1

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise OSError("the RFQ channel closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _send(self, opcode, payload):
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def send(self, obj):
        self._send(0x1, json.dumps(obj).encode())

    def recv(self, timeout):
        """The next text frame as JSON, or None when none arrives within `timeout`."""
        deadline = time.time() + timeout
        message = b""
        while True:
            left = deadline - time.time()
            if left <= 0 and not self.buf:
                return None
            self.sock.settimeout(max(left, 0.05))
            try:
                b0, b1 = self._read(2)
            except (socket.timeout, ssl.SSLError):
                return None
            self.sock.settimeout(10)
            opcode, n = b0 & 0x0F, b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if b1 & 0x80 else None
            data = self._read(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:
                self.open = False
                raise OSError("the RFQ channel closed")
            if opcode == 0x9:
                self._send(0xA, data)
                continue
            if opcode in (0x1, 0x0) and (opcode == 0x1 or message):
                message += data
                if b0 & 0x80:
                    try:
                        return json.loads(message.decode())
                    except ValueError:
                        message = b""
                continue
            # A binary frame (SBE: heartbeats, public channels) is dropped unread.

    def call(self, method, params, events, timeout=RESULT_SEC):
        rid = self.next_id
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "method": method, "params": params, "id": rid})
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = self.recv(deadline - time.time())
            if msg is None:
                break
            if msg.get("id") == rid:
                if msg.get("error"):
                    raise OSError("%s: %s" % (method, msg["error"].get("message") or msg["error"]))
                return msg.get("result")
            events.take(msg)
        raise OSError("%s was not answered" % method)

    def close(self):
        try:
            self._send(0x8, b"")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
        self.open = False


class Events:
    """The `rfq` channel's events in arrival order."""

    def __init__(self, sock):
        self.sock, self.all = sock, []

    def take(self, msg):
        params = msg.get("params") or {}
        if str(params.get("channel") or "").startswith("rfq") and params.get("data"):
            self.all.append(params["data"])

    def find(self, match, timeout, start=0):
        """The first event from the `start`th on that matches, already here or arriving within `timeout`."""
        deadline = time.time() + timeout
        seen = start
        while True:
            for i in range(seen, len(self.all)):
                if match(self.all[i]):
                    return self.all[i]
            seen = len(self.all)
            left = deadline - time.time()
            if left <= 0:
                return None
            try:
                msg = self.sock.recv(left)
            except OSError:
                return {"type": "__closed"}
            if msg is not None:
                self.take(msg)


def is_result(request_id):
    return lambda e: e.get("type") == "__closed" or (
        e.get("type") == "RESULT" and str((e.get("result") or {}).get("request_id") or "") == request_id)


def open_maker_quotes(events, rfq_id, side):
    """The makers' quotes still open on the side that answers ours, best first (each maker order's
    latest state wins): a maker selling answers a buy, a maker buying answers a sale."""
    latest = {}
    for e in events:
        q = e.get("quote") or {}
        if e.get("type") != "QUOTE" or str(e.get("rfq_id") or "") != rfq_id or q.get("role") != "MAKER":
            continue
        latest[str(q.get("order_id") or "")] = q
    answering = "SELL" if side == "BUY" else "BUY"
    out = []
    for order_id, q in latest.items():
        price = _num(q.get("price"))
        if order_id and q.get("side") == answering and q.get("state") == "OPENED" and price and price > 0:
            out.append({"order_id": order_id, "price": str(q["price"]), "quantity": _num(q.get("quantity")) or 0})
    return sorted(out, key=lambda q: float(q["price"]) * (1 if side == "BUY" else -1))


def quote_in_bound(q, side, limit, size, band):
    """(price, None) when a maker's quote is inside the bound and the band; (None, why) when not."""
    price = float(q["price"])
    if q["quantity"] + 1e-9 < size:
        return None, "the best quote was for %s of the %s approved" % (q["quantity"], size)
    if band and ((band[0] is not None and price < band[0]) or (band[1] is not None and price > band[1])):
        return None, "the best quote, %s, is outside Paradex's price band" % price
    if (price > limit + 1e-9) if side == "BUY" else (price + 1e-9 < limit):
        return None, ("the best quote asks %s per contract, over the %.4f the approved cost allows" % (price, limit)
                      if side == "BUY" else
                      "the best quote bids %s per contract, under the %.4f the approved minimum needs" % (price, limit))
    return q["price"], None


def rfq_fills(fills, price, filled, executed_ms, side):
    """An RFQ trade's own fills: Paradex lists them as BLOCK_TRADE fills under an order id of their
    own, so they are matched on side, price and time."""
    mine = sorted((f for f in fills if f.get("fill_type") in (None, "BLOCK_TRADE") and f.get("side") == side
                   and abs((_num(f.get("price")) or -1) - price) < 1e-9
                   and (_num(f.get("created_at")) or 0) >= executed_ms - FILL_SKEW_MS),
                  key=lambda f: _num(f.get("created_at")) or 0)
    out, seen = [], 0.0
    for f in mine:
        if seen + 1e-9 >= filled:
            break
        out.append(f)
        seen += _num(f.get("size")) or 0
    return out if seen + 1e-9 >= filled else None


def size_text(trader, name, size, none):
    """The size on the RFQ venue's own grid, which is not the book's; the market must be one it lists."""
    body = trader.get("/v1/rfqs/markets")
    info = {str(m.get("symbol")): str(m.get("venue_size_increment") or "") for m in body.get("markets_info") or []}
    if name not in info:
        raise _not_filled("Paradex takes no RFQ on %s. %s" % (name, none))
    step = _num(info[name])
    if not step:
        return repr(size)
    if abs(size / step - round(size / step)) > 1e-6:
        raise _not_filled("%s is not a multiple of Paradex's %s RFQ size step. %s" % (size, info[name], none))
    decimals = len(info[name].split(".")[1].rstrip("0")) if "." in info[name] else 0
    return "%.*f" % (decimals, size)


def _not_filled(why):
    import paradex
    return paradex.NotFilled(why)


def _anomaly(why):
    import paradex
    return paradex.Anomaly(why)


def per_contract_bound(side, bound, size, prep):
    import paradex
    if side == "SELL":
        return paradex.sell_floor(bound, size, prep["underlying"], prep["rate"], prep["cap"])
    return paradex.buy_ceiling(bound, size, prep["underlying"], prep["rate"], prep["cap"])


def trade(trader, name, size, side, bound, label, none):
    """One RFQ for the whole size, fill-or-kill: {order_id, filled, price, gross, fee}, or NotFilled."""
    import paradex
    prep = paradex.prepare(name, size, rfq=True)
    limit = per_contract_bound(side, bound, size, prep)
    text = size_text(trader, name, size, none)
    try:
        sock = Socket(WS_URL)
    except OSError as exc:
        raise _not_filled("could not reach Paradex's RFQ channel (%s). %s" % (exc, none))
    events = Events(sock)
    rfq_id = ""
    try:
        try:
            sock.call("auth", {"bearer": trader.jwt}, events)
            sock.call("subscribe", {"channel": "rfq"}, events)
        except OSError as exc:
            raise _not_filled("Paradex's RFQ channel did not log in (%s). %s" % (exc, none))
        try:
            queued = trader.post("/v1/rfqs", {"legs": [{"market": name, "ratio": "1", "side": "BUY"}],
                                              "quantity": text, "side": side, "label": label})
        except ParadexError as exc:
            raise _not_filled("Paradex did not open the RFQ (%s). %s" % (exc.detail or exc, none))
        created = events.find(is_result(str(queued.get("request_id") or "")), RESULT_SEC)
        if not created or created.get("type") == "__closed":
            raise _not_filled("Paradex did not confirm the RFQ within %ds. %s" % (RESULT_SEC, none))
        result = created.get("result") or {}
        if result.get("status") != "SUCCESS":
            raise _not_filled("Paradex refused the RFQ (%s). %s" % (result.get("message") or "no reason given", none))
        rfq_id = str(created.get("rfq_id") or "")
        if not rfq_id:
            raise _not_filled("Paradex opened the RFQ without an id. %s" % none)
        allowed = str(result.get("allowed_side") or "")
        if allowed and allowed not in ("TWO_WAY", side):
            raise _not_filled("Paradex took the RFQ only to %s, not to %s. %s" % (allowed.lower(), side.lower(), none))
        tried, last_why, band = set(), None, None
        deadline = time.time() + WINDOW_SEC
        while time.time() < deadline:
            mark = len(events.all)
            best = next((q for q in open_maker_quotes(events.all, rfq_id, side) if q["order_id"] not in tried), None)
            price, why = quote_in_bound(best, side, limit, size, band[:2] if band else None) if best else (None, None)
            if price and (not band or time.time() - band[2] > BAND_SEC):
                try:
                    bbo = trader.get("/v1/rfqs/%s/bbo" % rfq_id)
                    band = (_num(bbo.get("min_price")), _num(bbo.get("max_price")), time.time())
                except Unreadable:
                    band = None
                price, why = quote_in_bound(best, side, limit, size, band[:2] if band else None)
            if price:
                tried.add(best["order_id"])
                executed_ms = int(time.time() * 1000)
                since = len(events.all)
                try:
                    sent = trader.post("/v1/rfqs/%s/execute" % rfq_id,
                                       {"price": price, "quantity": text, "side": side, "label": label})
                except ParadexError as exc:
                    if not exc.answered:
                        raise _anomaly("Paradex may have received the RFQ execute (%s); it was not sent again. "
                                       "Check the account's positions before retrying." % exc)
                    last_why = "Paradex refused the execute (%s)" % (exc.detail or exc)
                    continue
                res = events.find(is_result(str(sent.get("request_id") or "")), RESULT_SEC, since)
                if not res or res.get("type") == "__closed":
                    raise _anomaly("Paradex queued the RFQ execute but did not say within %ds how it ended; it was "
                                   "not sent again. Check the account's positions before retrying." % RESULT_SEC)
                out = res.get("result") or {}
                if out.get("status") != "SUCCESS":
                    if out.get("never_sent") is not True:
                        raise _anomaly("Paradex reported the RFQ execute failed (%s) after it may have reached the "
                                       "venue; it was not sent again. Check the account's positions before "
                                       "retrying." % (out.get("message") or "no reason given"))
                    last_why = "Paradex refused the execute (%s)" % (out.get("message") or "no reason given")
                    continue
                order_id = str(out.get("order_id") or "")
                ended = events.find(lambda e: e.get("type") == "__closed" or (
                    e.get("type") == "TRADE" and str(e.get("rfq_id") or "") == rfq_id
                    and (e.get("trade") or {}).get("state") in ("EXECUTED", "REJECTED")) or (
                    e.get("type") == "QUOTE" and (e.get("quote") or {}).get("role") == "TAKER"
                    and str((e.get("quote") or {}).get("order_id") or "") == order_id
                    and (e.get("quote") or {}).get("state") == "CLOSED"
                    and any(w in str((e.get("quote") or {}).get("close_reason") or "")
                            for w in ("NO_MATCH", "EXPIRED", "CANCEL", "REJECT"))), FILL_SEC, since)
                if not ended or ended.get("type") == "__closed":
                    raise _anomaly("Paradex took the RFQ execute (order %s) but did not report the trade within %ds. "
                                   "Check the account's positions before retrying." % (order_id or "without an id",
                                                                                      FILL_SEC))
                if ended.get("type") == "TRADE" and ended["trade"].get("state") == "EXECUTED":
                    filled = _num(ended["trade"].get("quantity")) or size
                    if filled > size + 1e-9:
                        raise _anomaly("Paradex reported %s traded against %s approved. Stop and investigate."
                                       % (filled, size))
                    at = _num(ended["trade"].get("price")) or float(price)
                    gross, fee = at * filled, None
                    for _ in range(FILL_READS):
                        try:
                            rows = trader.get("/v1/fills", {"market": name, "page_size": "100"}).get("results") or []
                        except Unreadable:
                            rows = []
                        mine = rfq_fills(rows, at, filled, executed_ms, side)
                        if mine:
                            gross = sum((_num(f.get("size")) or 0) * (_num(f.get("price")) or 0) for f in mine)
                            fee = sum(_num(f.get("fee")) or 0 for f in mine)
                            break
                        time.sleep(0.4)
                    if fee is None:
                        # Traded, so it is reported; the fee is the most the taker fee can be, never a guess under it.
                        fee = paradex.fee_usd(prep["rate"], prep["cap"], prep["underlying"], at, filled) * paradex.FEE_SLACK
                    parts = paradex.market.parse(name)
                    if parts:
                        rail.remember_placed_from(trader.wallet, name, parts["expirySec"] + paradex.PLACED_FROM_GRACE_SEC)
                    return {"order_id": str(ended["trade"].get("trade_id") or order_id), "filled": filled,
                            "price": at, "gross": gross, "fee": fee}
                last_why = ("the venue rejected the trade (%s)" % (ended["trade"].get("reason") or "no reason given")
                            if ended.get("type") == "TRADE" else
                            "the quote was gone (%s)" % ended["quote"].get("close_reason"))
                continue
            if why:
                last_why = why
            got = events.find(lambda e: e.get("type") == "__closed" or (
                e.get("type") == "QUOTE" and str(e.get("rfq_id") or "") == rfq_id), max(0, deadline - time.time()), mark)
            if got and got.get("type") == "__closed":
                raise _not_filled("the connection to Paradex's RFQ channel closed. %s" % none)
        raise _not_filled("no maker quoted inside the approved bound within %ds%s. %s"
                          % (WINDOW_SEC, " (%s)" % last_why if last_why else "", none))
    finally:
        if rfq_id:
            try:
                trader.delete("/v1/rfqs/%s" % rfq_id)
            except Unreadable:
                pass
        sock.close()
