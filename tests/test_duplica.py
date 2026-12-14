"""2.13: «Duplica» nel Magazzino. La copia la fa WooCommerce (REST /products/{id}/duplicate); il
portale ne svuota i campi di servizio _tdic_*, così il giro notturno non la scambia per l'originale."""
import json
import unittest

import _ambiente  # noqa: F401  (prima dell'app)

from fastapi.testclient import TestClient

from app import wc_rest
from app.main import app


class WooFinto:
    def __init__(self):
        self.vecchio = False   # WooCommerce senza la REST di duplicazione
        self.prodotti = {
            700: {"id": 700, "name": "Radiatore Alu 600", "type": "simple", "status": "publish", "sku": "RAD600",
                  "global_unique_id": "8001234567897", "regular_price": "45.00", "sale_price": "", "price": "45.00",
                  "categories": [{"id": 3, "name": "Radiatori"}], "images": [], "attributes": [],
                  "meta_data": [{"id": 1, "key": "_tdic_gtin", "value": "8001234567897"},
                                {"id": 2, "key": "_tdic_synced", "value": "2026-11-20 10:00:00"},
                                {"id": 3, "key": "prezzo_installatore", "value": "39.00"}]},
            701: {"id": 701, "name": "Vecchio", "type": "simple", "status": "trash", "sku": "", "global_unique_id": "",
                  "meta_data": [], "categories": [], "images": []},
        }
        self.chiamate: list[tuple] = []

    async def __call__(self, site, method, path, params=None, json_body=None, base=wc_rest.BASE):
        self.chiamate.append((method, path, json_body))
        parti = path.strip("/").split("/")
        if len(parti) == 3 and parti[2] == "duplicate" and method == "POST":
            if self.vecchio:
                raise wc_rest.SiteError("Endpoint non trovato: WooCommerce non risponde o i permalink non sono attivi.")
            orig = self.prodotti[int(parti[1])]
            nuovo = max(self.prodotti) + 1
            # come WC_Admin_Duplicate_Product: bozza, «(Copia)», EAN vuoto, SKU unico, meta copiati;
            # la risposta è get_data(), non il formato REST
            self.prodotti[nuovo] = json.loads(json.dumps({
                **orig, "id": nuovo, "name": orig["name"] + " (Copia)", "status": "draft",
                "global_unique_id": "", "sku": (orig["sku"] + "-1") if orig["sku"] else "",
                "meta_data": [{**m, "id": 100 + i} for i, m in enumerate(orig["meta_data"])]}))
            return {"id": nuovo, "name": self.prodotti[nuovo]["name"], "category_ids": [3],
                    "meta_data": self.prodotti[nuovo]["meta_data"]}, {}
        if len(parti) == 2 and parti[0] == "products" and parti[1].isdigit():
            p = self.prodotti[int(parti[1])]
            if method == "PUT":
                for m in json_body.get("meta_data") or []:
                    p["meta_data"] = [x for x in p["meta_data"] if x["key"] != m["key"]] + [dict(m)]
                p.update({k: v for k, v in json_body.items() if k != "meta_data"})
            return json.loads(json.dumps(p)), {}
        return [], {"X-WP-TotalPages": "0"}


class Duplica(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._req = wc_rest._request
        cls.woo = WooFinto()
        wc_rest._request = cls.woo
        cls.c = TestClient(app)
        cls.c.__enter__()
        cls.c.headers.update({"Origin": "http://testserver"})
        assert cls.c.post("/api/auth/login", json={"email": "admin@example.com", "password": "provaprova123"}).status_code == 200
        cid = cls.c.post("/api/admin/clients", json={"name": "Duplica Srl", "content_lang": "IT"}).json()["id"]
        cls.sid = cls.c.post("/api/admin/sites", json={"client_id": cid, "name": "Negozio duplica",
                                                       "base_url": "https://duplica.example",
                                                       "wc_key": "ck_x", "wc_secret": "cs_x"}).json()["id"]

    @classmethod
    def tearDownClass(cls):
        cls.c.__exit__(None, None, None)
        wc_rest._request = cls._req

    def test_copia_in_bozza_senza_i_campi_del_portale(self):
        r = self.c.post(f"/api/sites/{self.sid}/magazzino/700/duplica")
        self.assertEqual(r.status_code, 200, r.text)
        riga = r.json()["prodotto"]
        self.assertEqual((riga["nome"], riga["stato"], riga["ean"], riga["sku"]),
                         ("Radiatore Alu 600 (Copia)", "draft", "", "RAD600-1"))
        copia = self.woo.prodotti[riga["id"]]
        meta = {m["key"]: m["value"] for m in copia["meta_data"]}
        self.assertEqual((meta["_tdic_gtin"], meta["_tdic_synced"]), ("", ""))
        self.assertEqual(meta["prezzo_installatore"], "39.00", "il resto della scheda si copia")
        # l'originale non si tocca
        orig = {m["key"]: m["value"] for m in self.woo.prodotti[700]["meta_data"]}
        self.assertEqual(orig["_tdic_gtin"], "8001234567897")
        self.assertFalse([c for c in self.woo.chiamate if c[0] == "PUT" and c[1] == "/products/700"])

    def test_la_copia_si_pubblica_dalla_scheda(self):
        nuovo = self.c.post(f"/api/sites/{self.sid}/magazzino/700/duplica").json()["prodotto"]["id"]
        r = self.c.put(f"/api/sites/{self.sid}/magazzino/{nuovo}/scheda",
                       json={"stato": "publish", "ean": "4006381333931"})   # «Salva e pubblica»
        self.assertEqual(r.status_code, 200, r.text)
        ultimo_put = next(c[2] for c in reversed(self.woo.chiamate) if c[0] == "PUT")
        self.assertEqual(ultimo_put, {"status": "publish", "global_unique_id": "4006381333931"})
        self.assertEqual(self.woo.prodotti[nuovo]["status"], "publish")
        self.assertEqual(r.json()["prodotto"]["stato"], "publish")

    def test_cestino_e_woocommerce_vecchio(self):
        r = self.c.post(f"/api/sites/{self.sid}/magazzino/701/duplica")
        self.assertEqual(r.status_code, 409)
        self.woo.vecchio = True
        try:
            r = self.c.post(f"/api/sites/{self.sid}/magazzino/700/duplica")
        finally:
            self.woo.vecchio = False
        self.assertEqual(r.status_code, 502)
        self.assertIn("aggiorna WooCommerce", r.json()["detail"])


if __name__ == "__main__":
    unittest.main()
