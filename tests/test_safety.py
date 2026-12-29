"""The safety rules that must never quietly give way: limits, the yes, the check's end time, the max loss,
the account, unrecorded orders, stops, old prices and selling twice."""

import copy
import datetime
import json
import os
import unittest

import test_broker as tb
from _load import load, ROOT, FIX

check, ticket, size = load("trader-risk", "check"), load("trader-broker", "ticket"), load("trader-budget", "size")
NOW, TODAY = tb.NOW, tb.TODAY
SELL = {"symbol": "TSLA", "side": "sell", "qty": "8", "type": "market", "time_in_force": "day"}
HOLD = {"cash": 1000, "positions": [{"ticker": "TSLA", "shares": 8, "lots": []}]}

with open(tb.CFG_PATH) as fh:
    CFG = json.load(fh)
with open(tb.PLAN_PATH) as fh:
    PLAN = json.load(fh)


def one(order, now=NOW, cfg=None, **kw):
    return check.check([order], cfg or CFG, now=check.parse_now(now), **kw)["results"][0]


class Limits(unittest.TestCase):
    CAPS = ("max_loss_per_trade_usd", "max_daily_loss_usd", "max_order_usd", "max_trades_per_day",
            "max_orders_per_day")

    def refused(self, key, value):
        c = dict(CFG, **{key: value})
        with self.assertRaises(check.RiskError) as e:
            check.check([tb.tsla()], c, now=check.parse_now(NOW))
        self.assertIn(key, str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(PLAN, c, today=TODAY)
        self.assertIn(key, str(e.exception))

    def test_a_limit_that_cannot_be_read_stops_everything(self):
        for k in self.CAPS:
            for v in ("$50", "fifty", "", "1,000", "50 USD", "nan", "inf", float("nan"), float("inf"), -5, 0, "0",
                      None, True, [50], {}):
                self.refused(k, v)
        for k in ("max_trades_per_day", "max_orders_per_day"):
            self.refused(k, 2.5)
        for k in ("min_order_usd", "min_reward_risk", "cash_buffer_pct"):
            for v in ("$5", None, -1, "off", True):
                self.refused(k, v)
        for v in (0, 101, "75%", None, "off"):
            self.refused("max_position_pct", v)
        for v in ("$5000", 0, True):
            self.refused("budget", v)

    def test_switches_and_the_blocked_list(self):
        for k in ("require_stop", "paper", "allow_options", "allow_margin", "allow_short", "pdt_guard"):
            for v in ("false", "true", 0, 1, None):
                self.refused(k, v)
        self.refused("blocked", "TSLA")

    def test_plain_numbers_and_off(self):
        o = tb.tsla(qty="9")
        self.assertEqual(one(o, cfg=dict(CFG, max_loss_per_trade_usd="50"))["verdict"], "BLOCK")
        res = check.check([o], dict(CFG, max_loss_per_trade_usd="off"), now=check.parse_now(NOW))
        self.assertEqual(res["results"][0]["verdict"], "PASS")
        self.assertIn("LIMIT OFF: max_loss_per_trade_usd", " ".join(res["warnings"]))
        self.assertEqual(size.size_trade(PLAN, dict(CFG, max_loss_per_trade_usd="50"), today=TODAY)["qty"], 8)

    def test_both_scripts_read_the_rules_the_same_way(self):
        def body(folder, name):
            with open(os.path.join(ROOT, folder, name)) as fh:
                t = fh.read()
            return t[t.index("CAPS = ("):t.index("    return c, bad, off\n")]
        self.assertEqual(body("trader-risk", "check.py"), body("trader-budget", "size.py"))


class TheYes(unittest.TestCase):
    def test_a_doubtful_yes_is_not_a_yes(self):
        o = tb.tsla()
        for r in ("yes never mind", "yes skip it", "yes, on second thought leave it", "yes for AAPL",
                  "yes, 8 shares at 100", "yes 370.04 shares", "yes sell 8 TSLA", "yes one share", "yes, limit order",
                  "yes don\u2019t", "yes \u274c", "yes \u0928\u0939\u0940\u0902", "yes tomorrow", "yes 50%", "yes half",
                  "yes AMZN", "yes 8 TSLA and 5 AMZN", "yes in the live account", "never mind yes"):
            self.assertFalse(ticket.parse_yes(r, o, ["TSLA"])[0], r)
        for r in ("yes", "Yes!", "y", "yes please", "yes, go ahead", "yes place it", "yes buy 8 shares of TSLA",
                  "yes 8 TSLA at market", "yes max loss $46.88", "yes, place this order"):
            self.assertTrue(ticket.parse_yes(r, o, ["TSLA"])[0], r)

    def test_a_dotted_ticker(self):
        o = {"symbol": "BRK.B", "side": "buy", "qty": "1", "type": "market", "time_in_force": "day"}
        self.assertTrue(ticket.parse_yes("yes 1 BRK.B", o)[0])
        self.assertFalse(ticket.parse_yes("yes 1 BRK.A", o)[0])


class Prices(unittest.TestCase):
    def test_an_old_price_cannot_measure_the_risk(self):
        o = tb.tsla(plan={})
        now = check.parse_now(NOW)
        r = one(o, prices={"TSLA": 364.18}, price_times={"TSLA": now - datetime.timedelta(days=30)})
        self.assertIn("price: the only TSLA price is over 15 minutes old", " ".join(r["reasons"]))
        r = one(o, prices={"TSLA": 364.18}, price_times={"TSLA": now - datetime.timedelta(minutes=2)})
        self.assertEqual(r["verdict"], "PASS")

    def test_an_exit_needs_no_fresh_price(self):
        now = check.parse_now(NOW)
        r = one(SELL, portfolio=HOLD, prices={"TSLA": 364.18}, price_times={"TSLA": now - datetime.timedelta(days=3)})
        self.assertEqual((r["kind"], r["verdict"]), ("exit", "PASS"))


class EndTime(unittest.TestCase):
    def test_when_a_pass_runs_out(self):
        self.assertEqual(one(tb.tsla())["valid_until"], "2026-10-19 10:30:00")
        self.assertEqual(one(tb.tsla(), now="2026-10-19 15:25")["valid_until"], "2026-10-19 15:31:00")
        t = check.parse_now("2026-10-19 10:05")
        r = one(tb.tsla(), prices={"TSLA": 364.0}, price_times={"TSLA": t})
        self.assertEqual(r["valid_until"], "2026-10-19 10:20:00")
        self.assertEqual(one(tb.tsla(), now="2026-11-27 12:25")["valid_until"], "2026-11-27 12:31:00")
        self.assertEqual(one(SELL, now="2026-10-19 15:55", portfolio=HOLD)["valid_until"], "2026-10-19 16:10:00")


class Unrecorded(unittest.TestCase):
    def rec(self, status, side="buy", fp="f1", **kw):
        return dict({"status": status, "date": TODAY, "symbol": "TSLA", "side": side, "qty": "8", "fingerprint": fp,
                     "kind": "entry" if side == "buy" else "exit", "max_loss": 46.88 if side == "buy" else None}, **kw)

    def test_an_approved_order_counts_until_its_result(self):
        st = {"orders": [self.rec("approved")]}
        res = check.check([tb.tsla(qty="7")], CFG, state=st, now=check.parse_now(NOW))
        self.assertIn("already approved", " ".join(res["results"][0]["reasons"]))
        self.assertEqual((res["today"]["entries_placed"], res["today"]["loss_at_risk"]), (1, 46.88))
        for last in ("denied", "failed", "canceled"):
            res = check.check([tb.tsla(qty="7")], CFG, state={"orders": [self.rec("approved"), self.rec(last)]},
                              now=check.parse_now(NOW))
            self.assertEqual((res["results"][0]["verdict"], res["today"]["entries_placed"]), ("PASS", 0), last)
        both = {"orders": [self.rec("approved"), self.rec("placed")]}
        self.assertEqual(check.check([tb.tsla()], CFG, state=both,
                                     now=check.parse_now(NOW))["today"]["entries_placed"], 1)
        part = {"orders": [self.rec("approved"), self.rec("placed"), {"status": "filled", "date": TODAY, "symbol": "TSLA",
                "side": "buy", "qty": "3"}, self.rec("canceled")]}
        self.assertEqual(check.check([tb.tsla()], CFG, state=part,
                                     now=check.parse_now(NOW))["today"]["entries_placed"], 1)

    def test_the_same_shares_are_not_sold_twice(self):
        for status in ("approved", "placed"):
            r = one(dict(SELL, qty="7"), portfolio=HOLD, state={"orders": [self.rec(status, "sell")]})
            self.assertEqual(r["verdict"], "BLOCK")
            self.assertIn("sold twice", " ".join(r["reasons"]))
        canceled = {"orders": [self.rec("placed", "sell"), self.rec("canceled", "sell")]}
        self.assertEqual(one(SELL, portfolio=HOLD, state=canceled)["verdict"], "PASS")
        half = {"orders": [self.rec("placed", "sell", qty="4")]}
        self.assertEqual(one(dict(SELL, qty="4"), portfolio=HOLD, state=half)["verdict"], "PASS")
        self.assertEqual(one(dict(SELL, qty="5"), portfolio=HOLD, state=half)["verdict"], "BLOCK")
        done = {"orders": [self.rec("placed", "sell", qty="4"),
                           {"status": "filled", "date": TODAY, "symbol": "TSLA", "side": "sell", "qty": "4"}]}
        left = {"cash": 1000, "positions": [{"ticker": "TSLA", "shares": 4, "lots": []}]}
        self.assertEqual(one(dict(SELL, qty="4"), portfolio=left, state=done)["verdict"], "PASS")


class Tickets(tb.Flow):
    """The same files and helpers as test_broker's Flow."""

    def approve(self, reply="yes", now=NOW):
        return tb.run(self.args("approve", "--index", "1", "--reply", reply, now=now))

    def edit(self, path, change):
        with open(path) as fh:
            doc = json.load(fh)
        change(doc)
        with open(path, "w") as fh:
            json.dump(doc, fh)

    def test_a_pass_runs_out(self):
        self.run_risk()
        self.check_account()
        for late in ("2026-10-19 10:30", "2026-10-19 15:58", "2026-10-19 20:00"):
            code, _, err = self.approve(now=late)
            self.assertEqual(code, 1)
            self.assertIn("ran out at 10:30", err)
        self.assertEqual(self.approve(now="2026-10-19 10:29")[0], 0)
        self.assertIn("do not send it", " ".join(tb.run(self.args("show", now="2026-10-19 10:31"))[1].split()))

    def test_a_check_from_an_older_version_does_not_count(self):
        self.run_risk()
        self.check_account()
        self.edit(self.risk, lambda d: d["results"][0].pop("valid_until"))
        self.assertIn("no end time", self.approve()[2])

    def test_changed_rules_or_plan_need_a_new_check(self):
        self.run_risk()
        self.check_account()
        self.edit(self.cfg, lambda c: c.update(max_loss_per_trade_usd=20))
        self.assertIn("rules changed", self.approve()[2])
        self.edit(self.cfg, lambda c: c.update(max_loss_per_trade_usd=50))
        self.edit(self.orders, lambda d: d["orders"][0]["plan"].update(stop=364.0))
        self.assertIn("plan changed", self.approve()[2])

    def test_the_max_loss_is_worked_out_not_copied(self):
        self.edit(self.orders, lambda d: d["orders"][0]["plan"].update(max_loss=1))
        self.run_risk()
        self.check_account()
        text = tb.run(self.args("show"))[1]
        self.assertIn("max loss about $46.88", text)
        self.assertEqual(self.approve()[0], 0)
        self.assertEqual(self.state_doc()["orders"][0]["max_loss"], 46.88)
        self.assertEqual(ticket.max_loss(tb.tsla(plan={"entry": 364.18, "max_loss": 1})), (46.88, 358.32))

    def test_the_account_must_be_checked_today_and_match(self):
        self.run_risk()
        code, text, _ = tb.run(self.args("show"))
        self.assertEqual(code, 1)
        self.assertIn("NOT CHECKED with Alpaca", text)
        self.assertNotIn('Reply "yes"', text)
        self.assertIn("NOT CHECKED", self.approve()[2])
        self.assertEqual(self.check_account("987654321")[0], 1)
        self.assertIn("WRONG ACCOUNT", self.approve()[2])
        self.assertEqual(self.check_account(now="2026-10-18 10:15")[0], 0)
        self.assertIn("NOT CHECKED", self.approve()[2])
        self.assertEqual(self.check_account()[0], 0)
        self.assertNotIn(tb.ACCOUNT, json.dumps(self.state_doc()))
        self.assertEqual(self.approve()[0], 0)

    def test_no_account_number_in_the_config(self):
        self.edit(self.cfg, lambda c: c.update(alpaca_account=""))
        code, _, err = self.check_account()
        self.assertEqual(code, 1)
        self.assertIn("alpaca_account", err)

    def test_canceled_after_placed(self):
        self.run_risk()
        self.check_account()
        self.approve()
        tb.run(self.args("result", "--index", "1", "--status", "placed"))
        self.assertEqual(tb.run(self.args("result", "--index", "1", "--status", "canceled"))[0], 0)
        self.assertEqual(tb.run(self.args("result", "--index", "1", "--status", "placed"))[0], 1)


if __name__ == "__main__":
    unittest.main()
