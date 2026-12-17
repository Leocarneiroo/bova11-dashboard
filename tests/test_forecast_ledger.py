import copy
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

from bova11_forecast_ledger import next_session, update_ledger  # noqa: E402

SP = ZoneInfo("America/Sao_Paulo")


def make_forecast(**overrides):
    forecast = {
        "date": "2026-12-16",
        "target_date": "2026-12-17",
        "spot": 161.05,
        "model": "referencia_hist",
        "version": "1.0.0",
        "signal": "alta",
        "p_up": 0.58,
        "lower": 158.67,
        "upper": 163.43,
        "reason": "teste controlado",
        "source_hash": "abc123",
        "extras": {"amostra": "restrita"},
    }
    forecast.update(overrides)
    return forecast


class NextSessionTests(unittest.TestCase):
    def test_regular_sessions_and_weekend(self):
        self.assertEqual(next_session("2026-12-16"), "2026-12-17")
        self.assertEqual(next_session("2026-12-18"), "2026-12-21")
        self.assertEqual(next_session("2026-01-02"), "2026-01-05")
        self.assertEqual(next_session("2027-01-04"), "2027-01-05")
        self.assertEqual(next_session("2027-12-29"), "2027-12-30")

    def test_2026_holidays_and_no_session_days(self):
        cases = {
            "2026-01-01": "2026-01-02",
            "2026-02-13": "2026-02-18",  # Carnaval 16 e 17; 18 é pregão especial
            "2026-02-18": "2026-02-19",
            "2026-04-03": "2026-04-06",
            "2026-04-21": "2026-04-22",
            "2026-05-01": "2026-05-04",
            "2026-06-04": "2026-06-05",
            "2026-09-07": "2026-09-08",
            "2026-10-12": "2026-10-13",
            "2026-11-02": "2026-11-03",
            "2026-11-20": "2026-11-23",
            "2026-12-23": "2026-12-28",  # 24, 25 e fim de semana
            "2026-12-24": "2026-12-28",
            "2026-12-25": "2026-12-28",
            "2026-12-28": "2026-12-29",
            "2026-12-29": "2026-12-30",
            "2026-09-06": "2026-09-08",
        }
        for date_iso, expected in cases.items():
            with self.subTest(date_iso=date_iso):
                self.assertEqual(next_session(date_iso), expected)

    def test_2027_calendar_and_cross_year(self):
        cases = {
            "2026-12-30": "2027-01-04",  # 31/12 sem sessão, 01/01 feriado, fim de semana
            "2026-12-31": "2027-01-04",
            "2027-01-01": "2027-01-04",
            "2027-02-05": "2027-02-10",  # 08 e 09/02 sem sessão
            "2027-02-10": "2027-02-11",
            "2027-03-25": "2027-03-29",  # 26/03 sem sessão
            "2027-04-20": "2027-04-22",  # 21/04 sem sessão
            "2027-05-26": "2027-05-28",  # 27/05 sem sessão
            "2027-09-06": "2027-09-08",  # 07/09 sem sessão
            "2027-10-11": "2027-10-13",  # 12/10 sem sessão
            "2027-11-01": "2027-11-03",  # 02/11 sem sessão
            "2027-11-12": "2027-11-16",  # 15/11 sem sessão
            "2027-12-23": "2027-12-27",  # 24/12 sem sessão e fim de semana
            "2027-12-27": "2027-12-28",
            "2027-12-29": "2027-12-30",
        }
        for date_iso, expected in cases.items():
            with self.subTest(date_iso=date_iso):
                self.assertEqual(next_session(date_iso), expected)

    def test_does_not_extrapolate_unknown_year(self):
        # 30/12/2027 é pregão, mas 31/12 não tem sessão e o próximo seria em 2028.
        self.assertIsNone(next_session("2027-12-30"))
        self.assertIsNone(next_session("2027-12-31"))
        self.assertIsNone(next_session("2028-01-03"))
        self.assertIsNone(next_session("2025-12-31"))

    def test_invalid_date_raises(self):
        for bad in ("2026-02-30", "17/12/2026", "20261217", "", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    next_session(bad)  # type: ignore[arg-type]


class UpdateLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "ledger.jsonl"

    @staticmethod
    def lines(path):
        if not path.exists():
            return []
        return path.read_text(encoding="utf-8").splitlines()

    def test_live_emission_and_settlement_exact_price(self):
        forecast = make_forecast()
        original = copy.deepcopy(forecast)
        issued = dt.datetime(2026, 12, 16, 18, 0, tzinfo=SP)

        records = update_ledger(self.path, forecast, {}, now=issued)
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(forecast, original)  # não muta a entrada

        # chaves originais preservadas + campos de ciclo de vida
        for key in original:
            self.assertEqual(record[key], original[key])
        self.assertEqual(record["issued_at"], "2026-12-16T18:00:00-03:00")
        self.assertEqual(record["origin"], "live")
        self.assertIsNone(record["actual_close"])
        self.assertIsNone(record["actual_return"])
        self.assertIsNone(record["hit"])
        self.assertIsNone(record["in_range"])

        settled = update_ledger(
            self.path,
            forecast,
            {"2026-12-17": 162.0},
            now=dt.datetime(2026, 12, 17, 18, 0, tzinfo=SP),
        )
        self.assertEqual(len(settled), 1)
        item = settled[0]
        self.assertEqual(item["actual_close"], 162.0)
        self.assertAlmostEqual(item["actual_return"], (162.0 - 161.05) / 161.05)
        self.assertIs(item["hit"], True)
        self.assertIs(item["in_range"], True)
        self.assertEqual(item["origin"], "live")
        self.assertEqual(item["issued_at"], "2026-12-16T18:00:00-03:00")

        # arquivo append-only: emissão original preservada, liquidação anexada
        lines = self.lines(self.path)
        self.assertEqual(len(lines), 2)
        first = json.loads(lines[0])
        self.assertIsNone(first["actual_close"])
        self.assertIsNone(first["hit"])

    def test_origin_window_and_timezone(self):
        forecast = make_forecast()
        aware_utc_live = dt.datetime(2026, 12, 16, 21, 0, tzinfo=dt.timezone.utc)
        r = update_ledger(self.path, forecast, {}, now=aware_utc_live)
        self.assertEqual(r[0]["origin"], "live")
        self.assertEqual(r[0]["issued_at"], "2026-12-16T18:00:00-03:00")

        # Em dezembro/2026 o fechamento é às 18h; antes disso é pre_close.
        cases = [
            (dt.datetime(2026, 12, 16, 17, 59, tzinfo=SP), "pre_close"),
            (dt.datetime(2026, 12, 16, 18, 0, tzinfo=SP), "live"),
            (dt.datetime(2026, 12, 17, 9, 59, tzinfo=SP), "live"),
            (dt.datetime(2026, 12, 17, 10, 0, tzinfo=SP), "late"),
        ]
        for i, (now, expected) in enumerate(cases):
            with self.subTest(now=now, expected=expected):
                path = Path(self.tmp.name) / f"origin_{i}.jsonl"
                forecast_i = make_forecast(model=f"m{i}", version="1")
                rec = update_ledger(path, forecast_i, {}, now=now)[0]
                self.assertEqual(rec["origin"], expected)

        # naive é interpretado em São Paulo
        naive_path = Path(self.tmp.name) / "naive.jsonl"
        f_naive = make_forecast(model="naive", version="1")
        rec = update_ledger(
            naive_path, f_naive, {}, now=dt.datetime(2026, 12, 16, 17, 59)
        )[0]
        self.assertEqual(rec["origin"], "pre_close")
        self.assertEqual(rec["issued_at"], "2026-12-16T17:59:00-03:00")

    def test_trading_hours_2026_and_2027(self):
        # 2026: 09/03 a 02/11 fecha às 17h.
        for hour, minute, expected in ((16, 59, "pre_close"), (17, 0, "live")):
            with self.subTest(periodo_17h=f"{hour}:{minute}"):
                path = Path(self.tmp.name) / f"close17_{hour}_{minute}.jsonl"
                f = make_forecast(
                    date="2026-03-09", target_date="2026-03-10", model="m17"
                )
                rec = update_ledger(
                    path,
                    f,
                    {},
                    now=dt.datetime(2026, 3, 9, hour, minute, tzinfo=SP),
                )[0]
                self.assertEqual(rec["origin"], expected)

        # Antes de 09/03/2026 e depois de 02/11/2026 o fechamento é às 18h.
        for date_iso, target_iso, hour, minute, expected in (
            ("2026-03-06", "2026-03-09", 17, 0, "pre_close"),
            ("2026-03-06", "2026-03-09", 18, 0, "live"),
            ("2026-11-03", "2026-11-04", 17, 59, "pre_close"),
            ("2026-11-03", "2026-11-04", 18, 0, "live"),
            ("2027-01-04", "2027-01-05", 17, 59, "pre_close"),
            ("2027-01-04", "2027-01-05", 18, 0, "live"),
        ):
            with self.subTest(date_iso=date_iso, hour=hour, minute=minute):
                path = Path(self.tmp.name) / f"hours_{date_iso}_{hour}_{minute}.jsonl"
                day = dt.date.fromisoformat(date_iso)
                f = make_forecast(
                    date=date_iso, target_date=target_iso, model="m18"
                )
                rec = update_ledger(
                    path,
                    f,
                    {},
                    now=dt.datetime(
                        day.year, day.month, day.day, hour, minute, tzinfo=SP
                    ),
                )[0]
                self.assertEqual(rec["origin"], expected)

        # O fechamento usado na liquidação é o do dia-alvo, não o de D.
        path = Path(self.tmp.name) / "target_close.jsonl"
        f = make_forecast(date="2026-10-30", target_date="2026-11-03")
        rec = update_ledger(
            path, f, {}, now=dt.datetime(2026, 10, 30, 17, 0, tzinfo=SP)
        )[0]
        self.assertEqual(rec["origin"], "live")
        pending = update_ledger(
            path,
            f,
            {"2026-11-03": 162.0},
            now=dt.datetime(2026, 11, 3, 17, 59, tzinfo=SP),
        )[0]
        self.assertIsNone(pending["actual_close"])
        settled = update_ledger(
            path,
            f,
            {"2026-11-03": 162.0},
            now=dt.datetime(2026, 11, 3, 18, 0, tzinfo=SP),
        )[0]
        self.assertEqual(settled["actual_close"], 162.0)

    def test_special_open_days(self):
        # 18/02/2026 (Cinzas): abertura às 13h.
        forecast = make_forecast(
            date="2026-02-13",
            target_date="2026-02-18",
            model="especial_2026",
        )
        path_live = Path(self.tmp.name) / "ash_live.jsonl"
        rec = update_ledger(
            path_live,
            forecast,
            {},
            now=dt.datetime(2026, 2, 18, 12, 59, tzinfo=SP),
        )[0]
        self.assertEqual(rec["origin"], "live")

        path_late = Path(self.tmp.name) / "ash_late.jsonl"
        rec = update_ledger(
            path_late,
            forecast,
            {},
            now=dt.datetime(2026, 2, 18, 13, 0, tzinfo=SP),
        )[0]
        self.assertEqual(rec["origin"], "late")

        # 10/02/2027: abertura às 13h; 08 e 09/02 sem sessão.
        f2027 = make_forecast(
            date="2027-02-05",
            target_date="2027-02-10",
            model="especial_2027",
        )
        path_2027_live = Path(self.tmp.name) / "ash_2027_live.jsonl"
        rec = update_ledger(
            path_2027_live,
            f2027,
            {},
            now=dt.datetime(2027, 2, 10, 12, 59, tzinfo=SP),
        )[0]
        self.assertEqual(rec["origin"], "live")

        path_2027_late = Path(self.tmp.name) / "ash_2027_late.jsonl"
        rec = update_ledger(
            path_2027_late,
            f2027,
            {},
            now=dt.datetime(2027, 2, 10, 13, 0, tzinfo=SP),
        )[0]
        self.assertEqual(rec["origin"], "late")

    def test_pre_close_does_not_block_valid_live_emission(self):
        pre_now = dt.datetime(2026, 12, 16, 14, 0, tzinfo=SP)
        live_now = dt.datetime(2026, 12, 16, 18, 0, tzinfo=SP)
        f_pre = make_forecast(spot=160.0)
        rec = update_ledger(self.path, f_pre, {}, now=pre_now)[0]
        self.assertEqual(rec["origin"], "pre_close")
        self.assertIsNone(rec["actual_close"])

        f_live = make_forecast(spot=161.05)
        records = update_ledger(self.path, f_live, {}, now=live_now)
        self.assertEqual(len(records), 2)
        by_origin = {r["origin"]: r for r in records}
        self.assertIn("pre_close", by_origin)
        self.assertIn("live", by_origin)
        self.assertEqual(by_origin["pre_close"]["issued_at"], "2026-12-16T14:00:00-03:00")
        self.assertEqual(by_origin["live"]["issued_at"], "2026-12-16T18:00:00-03:00")
        self.assertEqual(len(self.lines(self.path)), 2)

    def test_forced_replay_is_respected(self):
        forecast = make_forecast(origin="replay")
        rec = update_ledger(
            self.path,
            forecast,
            {},
            now=dt.datetime(2026, 12, 16, 18, 0, tzinfo=SP),
        )[0]
        self.assertEqual(rec["origin"], "replay")

        forecast_extras = make_forecast(model="m2", extras={"origin": "replay"})
        rec2 = update_ledger(
            self.path,
            forecast_extras,
            {},
            now=dt.datetime(2026, 12, 16, 18, 0, tzinfo=SP),
        )
        self.assertEqual(rec2[-1]["origin"], "replay")

        # replay e emissão automática são registros distintos
        normal = make_forecast(model="normal")
        update_ledger(
            self.path, normal, {}, now=dt.datetime(2026, 12, 16, 18, 0, tzinfo=SP)
        )
        replay_same = make_forecast(model="normal", origin="replay")
        records = update_ledger(
            self.path,
            replay_same,
            {},
            now=dt.datetime(2026, 12, 16, 18, 0, tzinfo=SP),
        )
        identities = {(r["model"], r["origin"]) for r in records}
        self.assertIn(("normal", "live"), identities)
        self.assertIn(("normal", "replay"), identities)

    def test_does_not_settle_future_or_without_exact_target_price(self):
        forecast = make_forecast()
        before_target_close = dt.datetime(2026, 12, 17, 10, 0, tzinfo=SP)
        rec = update_ledger(
            self.path,
            forecast,
            {"2026-12-17": 162.0},
            now=before_target_close,
        )[0]
        self.assertIsNone(rec["actual_close"])
        self.assertIsNone(rec["actual_return"])
        self.assertIsNone(rec["hit"])
        self.assertIsNone(rec["in_range"])

        after_close = dt.datetime(2026, 12, 17, 18, 0, tzinfo=SP)
        rec = update_ledger(
            self.path,
            forecast,
            {"2026-12-16": 999.0, "2026-12-18": 162.0},
            now=after_close,
        )[0]
        self.assertIsNone(rec["actual_close"])
        self.assertIsNone(rec["hit"])

        rec = update_ledger(
            self.path,
            forecast,
            {"2026-12-17": 162.0},
            now=after_close,
        )[0]
        self.assertEqual(rec["actual_close"], 162.0)
        self.assertIs(rec["hit"], True)

    def test_settles_all_pending_records_on_new_issuance(self):
        now_d15 = dt.datetime(2026, 12, 15, 20, 0, tzinfo=SP)
        now_d16 = dt.datetime(2026, 12, 16, 20, 0, tzinfo=SP)
        f15a = make_forecast(
            date="2026-12-15", target_date="2026-12-16", model="m15a", spot=160.0
        )
        f15b = make_forecast(
            date="2026-12-15", target_date="2026-12-16", model="m15b", spot=160.0
        )
        f16 = make_forecast(
            date="2026-12-16", target_date="2026-12-17", model="m16"
        )

        update_ledger(self.path, f15a, {}, now=now_d15)
        issued = update_ledger(self.path, f15b, {}, now=now_d15)
        self.assertTrue(all(r["actual_close"] is None for r in issued))

        # Emissão de D16 às 20h com o preço exato do fechamento de 16/12:
        # liquida os pendentes de D15 sem reenviá-los.
        records = update_ledger(
            self.path, f16, {"2026-12-16": 161.05}, now=now_d16
        )
        by_model = {r["model"]: r for r in records}
        for name in ("m15a", "m15b"):
            item = by_model[name]
            self.assertEqual(item["actual_close"], 161.05)
            self.assertAlmostEqual(
                item["actual_return"], (161.05 - 160.0) / 160.0
            )
            self.assertIs(item["hit"], True)
            self.assertIs(item["in_range"], True)
            self.assertEqual(item["origin"], "live")
            self.assertEqual(item["issued_at"], "2026-12-15T20:00:00-03:00")
        self.assertIsNone(by_model["m16"]["actual_close"])

        # append-only: 3 emissões + 2 liquidações; originais seguem pendentes.
        raw = [json.loads(line) for line in self.lines(self.path)]
        self.assertEqual(len(raw), 5)
        self.assertTrue(all(r["actual_close"] is None for r in raw[:3]))
        settled_models = {r["model"] for r in raw[3:]}
        self.assertEqual(settled_models, {"m15a", "m15b"})

    def test_settles_pending_on_idempotent_call(self):
        now_d15 = dt.datetime(2026, 12, 15, 20, 0, tzinfo=SP)
        now_d16 = dt.datetime(2026, 12, 16, 20, 0, tzinfo=SP)
        f15 = make_forecast(
            date="2026-12-15", target_date="2026-12-16", model="m15", spot=160.0
        )
        f16 = make_forecast(
            date="2026-12-16", target_date="2026-12-17", model="m16"
        )

        update_ledger(self.path, f15, {}, now=now_d15)
        update_ledger(self.path, f16, {}, now=now_d16)
        self.assertEqual(len(self.lines(self.path)), 2)

        # Repetição idempotente de D16, agora com o preço do alvo de D15.
        records = update_ledger(
            self.path,
            f16,
            {"2026-12-16": 161.05},
            now=dt.datetime(2026, 12, 16, 20, 5, tzinfo=SP),
        )
        by_model = {r["model"]: r for r in records}
        self.assertEqual(by_model["m15"]["actual_close"], 161.05)
        self.assertIs(by_model["m15"]["hit"], True)
        self.assertIsNone(by_model["m16"]["actual_close"])

        raw = [json.loads(line) for line in self.lines(self.path)]
        self.assertEqual(len(raw), 3)
        self.assertEqual(sum(1 for r in raw if r["model"] == "m16"), 1)
        self.assertEqual(sum(1 for r in raw if r["model"] == "m15"), 2)

        # Sem novas pendências elegíveis, a repetição não escreve.
        bytes_before = self.path.read_bytes()
        repeat = update_ledger(
            self.path,
            f16,
            {"2026-12-16": 161.05},
            now=dt.datetime(2026, 12, 16, 20, 5, tzinfo=SP),
        )
        self.assertEqual(records, repeat)
        self.assertEqual(self.path.read_bytes(), bytes_before)

    def test_hits_ties_abstention_and_range_boundaries(self):
        after_close = dt.datetime(2026, 12, 17, 18, 0, tzinfo=SP)

        # alta / queda / empate
        cases = [
            ("alta", 162.0, True, True),
            ("alta", 160.0, False, True),
            ("alta", 161.05, None, True),
            ("queda", 160.0, True, True),
            ("queda", 162.0, False, True),
            ("queda", 161.05, None, True),
        ]
        for i, (signal, close, hit, in_range) in enumerate(cases):
            path = Path(self.tmp.name) / f"hit_{i}.jsonl"
            f = make_forecast(model=f"m{i}", signal=signal)
            rec = update_ledger(
                path, f, {"2026-12-17": close}, now=after_close
            )[0]
            self.assertIs(rec["hit"], hit)
            self.assertIs(rec["in_range"], in_range)

        # empate registra retorno zero em fração
        tie_path = Path(self.tmp.name) / "tie.jsonl"
        tie = update_ledger(
            tie_path,
            make_forecast(model="tie", signal="alta"),
            {"2026-12-17": 161.05},
            now=after_close,
        )[0]
        self.assertEqual(tie["actual_return"], 0.0)
        self.assertIsNone(tie["hit"])

        # abstenção permanece com hit None e faixa calculada
        abst = update_ledger(
            Path(self.tmp.name) / "abst.jsonl",
            make_forecast(model="abst", signal="abstenção", p_up=None),
            {"2026-12-17": 162.0},
            now=after_close,
        )[0]
        self.assertIsNone(abst["hit"])
        self.assertIs(abst["in_range"], True)

        # limites da faixa são inclusivos
        lower_edge = update_ledger(
            Path(self.tmp.name) / "lower.jsonl",
            make_forecast(model="lower", lower=161.05, upper=161.05),
            {"2026-12-17": 161.05},
            now=after_close,
        )[0]
        self.assertIs(lower_edge["in_range"], True)

        outside = update_ledger(
            Path(self.tmp.name) / "outside.jsonl",
            make_forecast(model="outside", lower=150.0, upper=160.0),
            {"2026-12-17": 162.0},
            now=after_close,
        )[0]
        self.assertIs(outside["in_range"], False)

        # sem faixa informada, não inventa in_range
        no_range = update_ledger(
            Path(self.tmp.name) / "norange.jsonl",
            make_forecast(model="norange", lower=None, upper=None),
            {"2026-12-17": 162.0},
            now=after_close,
        )[0]
        self.assertIsNone(no_range["in_range"])

    def test_extras_optional_and_signals_without_probability(self):
        now = dt.datetime(2026, 12, 16, 18, 0, tzinfo=SP)

        no_extras = make_forecast(model="sem_extras", signal="alta", p_up=None)
        del no_extras["extras"]
        rec = update_ledger(self.path, no_extras, {}, now=now)[0]
        self.assertIsNone(rec["p_up"])
        self.assertEqual(rec["extras"], {})
        self.assertEqual(rec["signal"], "alta")
        self.assertEqual(rec["origin"], "live")

        no_pup = make_forecast(model="sem_pup", signal="queda")
        del no_pup["p_up"]
        del no_pup["extras"]
        records = update_ledger(self.path, no_pup, {}, now=now)
        item = next(r for r in records if r["model"] == "sem_pup")
        self.assertIsNone(item["p_up"])
        self.assertEqual(item["extras"], {})

        none_extras = make_forecast(model="extras_none", extras=None)
        records = update_ledger(self.path, none_extras, {}, now=now)
        item = next(r for r in records if r["model"] == "extras_none")
        self.assertEqual(item["extras"], {})

        bad_path = Path(self.tmp.name) / "bad_extras.jsonl"
        bad = make_forecast(extras="texto")
        with self.assertRaises(ValueError):
            update_ledger(bad_path, bad, {}, now=now)
        self.assertFalse(bad_path.exists())

    def test_idempotency_and_model_version_separation(self):
        now = dt.datetime(2026, 12, 16, 18, 0, tzinfo=SP)
        f = make_forecast()
        r1 = update_ledger(self.path, f, {}, now=now)
        bytes_before = self.path.read_bytes()
        r2 = update_ledger(self.path, f, {}, now=now)
        self.assertEqual(r1, r2)
        self.assertEqual(self.path.read_bytes(), bytes_before)
        self.assertEqual(len(self.lines(self.path)), 1)

        # liquidação idempotente
        settled_now = dt.datetime(2026, 12, 17, 18, 0, tzinfo=SP)
        s1 = update_ledger(self.path, f, {"2026-12-17": 162.0}, now=settled_now)
        count_after_settle = len(self.lines(self.path))
        bytes_settled = self.path.read_bytes()
        s2 = update_ledger(self.path, f, {"2026-12-17": 162.0}, now=settled_now)
        self.assertEqual(s1, s2)
        self.assertEqual(self.path.read_bytes(), bytes_settled)
        self.assertEqual(len(self.lines(self.path)), count_after_settle)

        # modelos e versões diferentes coexistem
        f_model = make_forecast(model="outro_modelo")
        f_version = make_forecast(version="2.0.0")
        records = update_ledger(self.path, f_model, {}, now=now)
        records = update_ledger(self.path, f_version, {}, now=now)
        self.assertEqual(len(records), 3)
        bytes_before_conflict = self.path.read_bytes()

        # mesmo modelo/versão/data/alvo com conteúdo diferente é rejeitado
        conflict = make_forecast(signal="queda")
        with self.assertRaises(ValueError):
            update_ledger(self.path, conflict, {}, now=now)
        self.assertEqual(self.path.read_bytes(), bytes_before_conflict)

    def test_settlement_is_immutable_after_first_close(self):
        now = dt.datetime(2026, 12, 16, 18, 0, tzinfo=SP)
        f = make_forecast()
        update_ledger(self.path, f, {}, now=now)
        after_close = dt.datetime(2026, 12, 17, 18, 0, tzinfo=SP)
        first = update_ledger(self.path, f, {"2026-12-17": 162.0}, now=after_close)[0]
        bytes_after = self.path.read_bytes()
        second = update_ledger(self.path, f, {"2026-12-17": 150.0}, now=after_close)[0]
        self.assertEqual(first, second)
        self.assertEqual(self.path.read_bytes(), bytes_after)

    def test_validation_errors_do_not_touch_file(self):
        now = dt.datetime(2026, 12, 16, 18, 0, tzinfo=SP)
        bad_cases = [
            make_forecast(signal="neutro"),
            make_forecast(p_up=1.2),
            make_forecast(lower=170.0, upper=160.0),
            make_forecast(lower=160.0, upper=None),
            make_forecast(target_date="2026-12-18"),  # não é o próximo pregão
            make_forecast(date="2026-12-12", target_date="2026-12-14"),  # sábado
            make_forecast(date="2026-12-09", target_date="2026-12-15"),
            make_forecast(date="2028-01-03", target_date="2028-01-04"),
            make_forecast(spot=0),
            make_forecast(source_hash=""),
        ]
        for bad in bad_cases:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    update_ledger(self.path, bad, {}, now=now)
                self.assertFalse(self.path.exists())

        missing = make_forecast()
        del missing["source_hash"]
        with self.assertRaises(ValueError):
            update_ledger(self.path, missing, {}, now=now)
        self.assertFalse(self.path.exists())

        # preço inválido ou chave fora de ISO também valida antes de escrever
        f = make_forecast()
        for prices in (
            {"17/12/2026": 162.0},
            {"2026-12-17": -1.0},
            {"2026-12-17": float("nan")},
            {"2026-12-17": True},
        ):
            with self.subTest(prices=prices):
                with self.assertRaises(ValueError):
                    update_ledger(self.path, f, prices, now=now)
                self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
