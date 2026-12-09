from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from api import app


def png(shade):
    buffer = BytesIO()
    Image.new("L", (20, 20), shade).save(buffer, "PNG")
    return buffer.getvalue()


def recognize_fixture(data):
    with Image.open(BytesIO(data)) as image:
        shade = image.getpixel((0, 0))[0]
    return [f"商户:测试店{shade}", "交易日期 2026-11-28", "商品小计 28.50", "实付 25.50"], 0.86


class LedgerTest(unittest.TestCase):
    def test_concurrency_edit_isolation_restart(self):
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"RECEIPT_DB": f"{directory}/test.db"}):
            with TestClient(app) as client, patch("api.recognize_with_confidence", side_effect=recognize_fixture):
                def upload(index):
                    response = client.post("/receipts", params={"user_id": f"user{index}"},
                                           files={"file": ("test.png", png(index * 50))})
                    self.assertEqual(response.status_code, 201)
                    return response.json()

                with ThreadPoolExecutor(max_workers=3) as pool:
                    records = list(pool.map(upload, (1, 2, 3)))
                self.assertEqual(len({row["id"] for row in records}), 3)
                for index, row in enumerate(records, 1):
                    self.assertEqual(row["suggestion"]["merchant"], f"测试店{index * 50}")
                    self.assertEqual(row["suggestion"]["amount_cents"], 2550)
                    owned = client.get("/receipts", params={"user_id": f"user{index}"}).json()
                    self.assertEqual([item["id"] for item in owned], [row["id"]])
                path = f'/receipts/{records[0]["id"]}'
                for suffix in ("", "/image"):
                    self.assertEqual(client.get(path + suffix, params={"user_id": "user2"}).status_code, 404)
                entry = {"merchant": "测试店50", "amount_cents": 2450, "receipt_date": "2026-11-28", "category": "购物"}
                self.assertEqual(client.patch(path, params={"user_id": "user2"}, json=entry).status_code, 404)
                self.assertEqual(client.patch(path, params={"user_id": "user1"}, json=entry).status_code, 200)
                self.assertEqual(client.get("/receipts", params={"user_id": "user1", "category": "餐饮"}).json(), [])
                filtered = client.get("/receipts", params={"user_id": "user1", "category": "购物", "start": "2026-11-01"}).json()
                self.assertEqual([row["id"] for row in filtered], [records[0]["id"]])
                self.assertEqual(client.post("/receipts?user_id=user1", files={"file": ("bad.png", b"broken")}).status_code, 422)
                with patch("api.recognize_with_confidence", side_effect=RuntimeError("model unavailable")):
                    with self.assertLogs("api", level="ERROR"):
                        failed = upload(3)
                    self.assertEqual(failed["status"], "failed")
                    self.assertTrue(failed["error"])

            with TestClient(app) as restarted:
                stats = restarted.get("/stats/monthly?user_id=user1&month=2026-11").json()
                self.assertEqual(stats["total_cents"], 2450)
                self.assertEqual(restarted.get(path + "/image?user_id=user1").content, png(50))
                self.assertEqual(restarted.get(path + "?user_id=user1").json()["suggestion"]["amount_cents"], 2550)


    def test_duplicate_currency_category_confidence_and_export(self):
        from ledger import export_csv

        with TemporaryDirectory() as directory, patch.dict("os.environ", {"RECEIPT_DB": f"{directory}/test.db"}):
            with TestClient(app) as client, patch(
                "api.recognize_with_confidence", return_value=(
                    ["商户:星河便利店", "交易日期:2026-11-28", "实付 USD $25.50"], 0.86,
                ),
            ):
                def create(user, shade):
                    response = client.post("/receipts", params={"user_id": user},
                                           files={"file": ("test.png", png(shade))})
                    self.assertEqual(response.status_code, 201)
                    return response.json()

                first = create("user1", 50)
                duplicate = create("user1", 50)
                other = create("user2", 50)
                second = create("user1", 100)
                self.assertIsNone(first["duplicate_of"])
                self.assertEqual(duplicate["duplicate_of"], first["id"])
                self.assertIsNone(other["duplicate_of"])
                self.assertEqual(first["suggestion"]["currency"], "USD")
                self.assertEqual(first["suggestion"]["category"], "购物")
                self.assertEqual(first["suggestion"]["amount_cents"], 2550)
                self.assertEqual(first["ocr_confidence"], 0.86)
                entry = dict(merchant="=测试", amount_cents=2550, receipt_date="2026-11-28",
                             category="购物", currency="USD")
                for row, currency in ((first, "USD"), (second, "EUR")):
                    response = client.patch(f'/receipts/{row["id"]}?user_id=user1', json=dict(entry, currency=currency))
                    self.assertEqual(response.status_code, 200)
                path = f'/receipts/{duplicate["id"]}?user_id=user1'
                self.assertEqual(client.patch(path, json=entry).status_code, 409)
                totals = client.get("/stats/monthly?user_id=user1&month=2026-11").json()
                self.assertEqual(totals["totals"], {"USD": 2550, "EUR": 2550})
                self.assertIsNone(totals["total_cents"])
                rows = client.get("/receipts?user_id=user1&category=购物").json()
                csv = export_csv(rows).decode("utf-8-sig")
                self.assertIn("'=测试", csv)
                self.assertIn("USD,25.50", csv)
                self.assertNotIn(other["id"], csv)
                self.assertEqual(client.patch(path, json=dict(entry, acknowledge_duplicate=True)).status_code, 200)
                first_path = f'/receipts/{first["id"]}'
                self.assertEqual(client.delete(first_path, params={"user_id": "user2"}).status_code, 404)
                self.assertEqual(client.delete(first_path, params={"user_id": "user1"}).status_code, 204)
                self.assertEqual(client.get(first_path + "/image", params={"user_id": "user1"}).status_code, 404)
                self.assertIsNone(client.get(path).json()["duplicate_of"])
                self.assertIsNone(client.get(f'/receipts/{other["id"]}?user_id=user2').json()["duplicate_of"])
                totals = client.get("/stats/monthly?user_id=user1&month=2026-11").json()
                self.assertEqual(totals["totals"], {"USD": 2550, "EUR": 2550})


    def test_custom_users_history_and_monthly_currency_totals(self):
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"RECEIPT_DB": f"{directory}/test.db"}):
            with TestClient(app) as client, patch(
                "api.recognize_with_confidence", return_value=(["清晰的小票"], 0.9),
            ):
                old = client.get("/users").json()
                self.assertEqual([user["id"] for user in old], ["user1", "user2", "user3"])
                new_user = client.post("/users", json={"name": "旅行账本"}).json()
                owner = new_user["id"]
                self.assertEqual(client.post("/users", json={"name": " 旅行账本 "}).status_code, 409)
                self.assertEqual(client.post("/users", json={"name": " 家用账本 "}).status_code, 201)

                def create(user_id, shade, fields=None):
                    params = {"user_id": user_id}
                    response = client.post("/receipts", params=params, files={"file": ("test.png", png(shade))})
                    self.assertEqual(response.status_code, 201)
                    identity = response.json()["id"]
                    if fields:
                        self.assertEqual(client.patch(f"/receipts/{identity}", params=params, json=fields).status_code, 200)
                    return identity

                entry = {"merchant": "便利店", "receipt_date": "2026-11-28", "category": "购物"}
                first = create(owner, 20, dict(entry, currency="CNY", amount_cents=2550))
                second = create(owner, 50, dict(entry, currency="CNY", category="餐饮", amount_cents=450))
                third = create(owner, 80, dict(entry, currency="JPY", amount_cents=120000))
                pending = create(owner, 100)
                create("user1", 120, dict(entry, currency="CNY", amount_cents=800))

                renamed = client.patch(f"/users/{owner}", json={"name": "小张的旅行账本"})
                self.assertEqual(renamed.json(), {"id": owner, "name": "小张的旅行账本"})
                params = {"user_id": owner}
                history = client.get("/receipts", params=params).json()
                self.assertEqual({row["id"] for row in history}, {first, second, third, pending})
                filtered = client.get("/receipts", params=dict(params, start="2026-11-28", end="2026-11-28")).json()
                self.assertEqual({row["id"] for row in filtered}, {first, second, third})
                stats = client.get("/stats/monthly", params=dict(params, month="2026-11")).json()
                self.assertEqual(stats["totals"], {"CNY": 3000, "JPY": 120000})

            with TestClient(app) as restarted:
                self.assertIn({"id": owner, "name": "小张的旅行账本"}, restarted.get("/users").json())
                self.assertEqual(len(restarted.get("/receipts", params={"user_id": owner}).json()), 4)


if __name__ == "__main__":
    unittest.main()
