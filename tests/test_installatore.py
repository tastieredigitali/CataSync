"""2.12: prezzo installatore (plugin TD Prezzo Installatore sul sito), acceso sito per sito.

Acceso, si scrive accanto a prezzo e scontato (catalogo, schede, prezzi in blocco, Magazzino) e
va sul sito nel meta «prezzo_installatore» insieme agli altri prezzi. Spento, non parte niente.
WooCommerce è finto: si guarda cosa riceve."""
import json
import unittest

import _ambiente  # noqa: F401  (prima dell'app)

from fastapi.testclient import TestClient

from app import scheduler, wc_rest
from app.db import SessionLocal
from app.main import app
from app.models import Job, JobItem, Site

EAN = "4006381333931"
SCHEDA = json.dumps({"gtin": EAN, "title": "Caldaia Eco", "description": "Caldaia a condensazione",
                     "images": ["https://negozio.example/caldaia.jpg"]})


class WooFinto:
    def __init__(self):
        self.prodotti = {
            500: {"id": 500, "name": "Caldaia Eco", "type": "simple", "status": "publish", "global_unique_id": EAN,
                  "sku": "", "regular_price": "100.00", "sale_price": "", "price": "100.00",
                  "categories": [{"id": 15, "name": "Caldaie"}], "images": [], "attributes": [],
                  "description": "Caldaia", "short_description": "", "meta_data": []},
            501: {"id": 501, "name": "Pompa", "type": "variable", "status": "publish", "global_unique_id": "",
                  "sku": "P1", "regular_price": "", "sale_price": "", "price": "50", "categories": [], "images": [],
                  "attributes": [], "meta_data": []},
        }
        self.chiamate: list[tuple] = []

    async def __call__(self, site, method, path, params=None, json_body=None, base=wc_rest.BASE):
        self.chiamate.append((method, path, dict(params or {}), json_body))
        params = params or {}
        if path == "/products" and method == "GET":
            if params.get("global_unique_id"):
                return [dict(p) for p in self.prodotti.values() if p["global_unique_id"] == params["global_unique_id"]], {}
            if "page" in params:   # Magazzino
                return [dict(p) for p in self.prodotti.values()], {"X-WP-Total": "2", "X-WP-TotalPages": "1"}
            return [], {"X-WP-Total": "0", "X-WP-TotalPages": "0"}
        if path == "/products/categories" and method == "GET":
            return [{"id": 15, "name": "Caldaie", "parent": 0, "count": 1}], {"X-WP-TotalPages": "1"}
        if path.startswith("/products/") and path.rsplit("/", 1)[1].isdigit():
            p = self.prodotti[int(path.rsplit("/", 1)[1])]
            if method == "GET":
                return json.loads(json.dumps(p)), {}
            if method == "PUT":
                for m in json_body.get("meta_data") or []:   # come WooCommerce: stessa chiave = aggiorna
                    p["meta_data"] = [x for x in p["meta_data"] if x["key"] != m["key"]] + [dict(m)]
                p.update({k: v for k, v in json_body.items() if k != "meta_data"})
                return json.loads(json.dumps(p)), {}
        if method == "GET":
            return [], {"X-WP-TotalPages": "0"}
        return {}, {}

    def ultimo_put(self) -> dict:
        return next(c[3] for c in reversed(self.chiamate) if c[0] == "PUT")

    def meta_installatore(self, corpo: dict):
        return next((m["value"] for m in corpo.get("meta_data") or [] if m["key"] == wc_rest.META_INSTALLATORE), None)


class PrezzoInstallatore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._req = wc_rest._request
        cls.woo = WooFinto()
        wc_rest._request = cls.woo
        cls.c = TestClient(app)
        cls.c.__enter__()
        cls.c.headers.update({"Origin": "http://testserver"})
        cls.entra("admin@example.com")
        cls.cid = cls.c.post("/api/admin/clients", json={"name": "Installatori Srl", "content_lang": "IT"}).json()["id"]
        r = cls.c.post("/api/admin/sites", json={"client_id": cls.cid, "name": "Negozio installatori",
                                                 "base_url": "https://negozio.example", "wc_key": "ck_x", "wc_secret": "cs_x"})
        cls.sid = r.json()["id"]
        cls.c.post("/api/admin/users", json={"email": "installatori@example.com", "password": "provaprova123",
                                             "role": "client", "client_id": cls.cid})

    @classmethod
    def tearDownClass(cls):
        cls.c.__exit__(None, None, None)
        wc_rest._request = cls._req

    @classmethod
    def entra(cls, email):
        cls.c.post("/api/auth/logout")
        assert cls.c.post("/api/auth/login", json={"email": email, "password": "provaprova123"}).status_code == 200

    def acceso(self, valore: bool, **altro):
        db = SessionLocal()
        site = db.get(Site, self.sid)
        site.prezzo_installatore = valore
        for k, v in altro.items():
            setattr(site, k, v)
        db.commit()
        db.close()

    def riga(self, **campi) -> int:
        db = SessionLocal()
        job = Job(site_id=self.sid, label="Carico", status="done", total=1)
        db.add(job)
        db.flush()
        item = JobItem(job_id=job.id, gtin=EAN, normalized=SCHEDA, title="Caldaia Eco", wc_category_id=15,
                       **{"status": "pushed", "wc_product_id": 500, "regular_price": "100.00", **campi})
        db.add(item)
        db.commit()
        iid = item.id
        db.close()
        return iid

    def stato(self, iid) -> JobItem:
        db = SessionLocal()
        r = db.get(JobItem, iid)
        db.close()
        return r

    def setUp(self):
        self.acceso(False, write_policy="")
        self.entra("installatori@example.com")

    def test_1_impostazione_del_sito(self):
        self.entra("admin@example.com")
        sito = lambda: next(s for s in self.c.get("/api/admin/sites").json() if s["id"] == self.sid)  # noqa: E731
        self.assertFalse(sito()["prezzo_installatore"])
        dati = {k: sito()[k] for k in ("client_id", "name", "base_url")}
        self.assertEqual(self.c.put(f"/api/admin/sites/{self.sid}", json={**dati, "prezzo_installatore": True}).status_code, 200)
        self.assertTrue(sito()["prezzo_installatore"])
        self.entra("installatori@example.com")
        self.assertTrue(next(s for s in self.c.get("/api/sites").json() if s["id"] == self.sid)["prezzo_installatore"])

    def test_2_pubblicazione(self):
        self.acceso(True)
        iid = self.riga()
        r = self.c.post(f"/api/sites/{self.sid}/catalogo/bulk",
                        json={"item_ids": [iid], "regular_price": "100", "sale_price": "", "installer_price": "79,90"})
        self.assertEqual(r.json()["aggiornate"], 1)
        self.assertEqual(self.c.post(f"/api/items/{iid}/pubblica").json()["stato"], "pushed")
        corpo = self.woo.ultimo_put()
        self.assertEqual((corpo["regular_price"], self.woo.meta_installatore(corpo)), ("100.00", "79.90"))
        self.assertEqual(wc_rest.prezzo_installatore(self.woo.prodotti[500]), "79.90")

        # svuotato nel portale: sul sito si toglie, come lo scontato
        self.c.post(f"/api/sites/{self.sid}/catalogo/bulk", json={"item_ids": [iid], "installer_price": ""})
        self.c.post(f"/api/items/{iid}/pubblica")
        self.assertEqual(self.woo.meta_installatore(self.woo.ultimo_put()), "")

        # negozio spento: il meta non parte, anche se la riga ha il prezzo
        self.c.post(f"/api/sites/{self.sid}/catalogo/bulk", json={"item_ids": [iid], "installer_price": "70"})
        self.acceso(False)
        self.c.post(f"/api/items/{iid}/pubblica")
        self.assertIsNone(self.woo.meta_installatore(self.woo.ultimo_put()))

        # prezzi su «Mai»: niente prezzi, quindi niente prezzo installatore
        self.acceso(True, write_policy=json.dumps({"prices": "skip"}))
        self.c.post(f"/api/sites/{self.sid}/catalogo/bulk", json={"item_ids": [iid], "installer_price": "71"})
        self.c.post(f"/api/items/{iid}/pubblica")
        corpo = self.woo.ultimo_put()
        self.assertNotIn("regular_price", corpo)
        self.assertIsNone(self.woo.meta_installatore(corpo))

    def test_3_modifica_scheda_e_catalogo(self):
        self.acceso(True)
        iid = self.riga()
        r = self.c.put(f"/api/items/{iid}", json={"title": "Caldaia Eco", "description": "Caldaia",
                                                  "images": ["https://negozio.example/caldaia.jpg"], "category_id": 15,
                                                  "regular_price": "100", "installer_price": "€ 85,5"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.stato(iid).installer_price, "85.50")
        self.assertEqual(self.c.get(f"/api/items/{iid}/preview").json()["product"]["installer_price"], "85.50")
        riga = next(x for x in self.c.get(f"/api/sites/{self.sid}/catalogo").json()["righe"] if x["item_id"] == iid)
        self.assertEqual(riga["installer_price"], "85.50")
        # «Imposta prezzo» in blocco non lo tocca
        self.c.post(f"/api/sites/{self.sid}/catalogo/bulk", json={"item_ids": [iid], "regular_price": "120"})
        self.assertEqual((self.stato(iid).regular_price, self.stato(iid).installer_price), ("120.00", "85.50"))

    def test_4_prezzi_in_blocco(self):
        self.acceso(True)
        iid = self.riga(sale_price="90.00")
        job_id = self.stato(iid).job_id
        r = self.c.post(f"/api/jobs/{job_id}/prices", json={"text": f"{EAN} 129,90 - 99,90"})
        self.assertEqual(r.json()["updated"], 1)
        r = self.stato(iid)
        self.assertEqual((r.regular_price, r.sale_price, r.installer_price), ("129.90", "", "99.90"))
        self.assertEqual(self.c.get(f"/api/jobs/{job_id}/prices/template").json()["text"], f"{EAN} 129.90 - 99.90")
        # tre colonne: l'installatore resta com'era
        self.c.post(f"/api/jobs/{job_id}/prices", json={"text": f"{EAN}\t130\t110"})
        self.assertEqual(self.stato(iid).installer_price, "99.90")

        self.acceso(False)
        self.c.post(f"/api/jobs/{job_id}/prices", json={"text": f"{EAN} 140 - 50"})
        r = self.stato(iid)
        self.assertEqual((r.regular_price, r.installer_price), ("140.00", "99.90"))   # la quarta colonna si ignora
        self.assertEqual(self.c.get(f"/api/jobs/{job_id}/prices/template").json()["text"], f"{EAN} 140.00")

    def test_5_magazzino(self):
        self.acceso(True)
        iid = self.riga()
        self.woo.prodotti[500]["meta_data"] = [{"id": 9, "key": wc_rest.META_INSTALLATORE, "value": "75.00"}]
        d = self.c.get(f"/api/sites/{self.sid}/magazzino").json()
        lista = next(c for c in reversed(self.woo.chiamate) if c[1] == "/products" and "page" in c[2])
        self.assertIn("meta_data", lista[2]["_fields"])
        self.assertEqual(next(p for p in d["prodotti"] if p["id"] == 500)["installatore"], "75.00")
        self.assertEqual(self.c.get(f"/api/sites/{self.sid}/magazzino/500/scheda").json()["installatore"], "75.00")

        # solo l'installatore, su un prodotto con lo scontato già sbagliato: il controllo sullo sconto non scatta
        self.woo.prodotti[500]["sale_price"] = "120.00"
        r = self.c.patch(f"/api/sites/{self.sid}/magazzino/500", json={"installatore": "89,90"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.woo.ultimo_put(), {"meta_data": [{"key": wc_rest.META_INSTALLATORE, "value": "89.90"}]})
        self.assertEqual(r.json()["prodotto"]["installatore"], "89.90")
        self.assertEqual(self.stato(iid).installer_price, "89.90")
        self.woo.prodotti[500]["sale_price"] = ""

        self.assertEqual(self.c.patch(f"/api/sites/{self.sid}/magazzino/500", json={"installatore": "tanto"}).status_code, 400)
        self.assertEqual(self.c.patch(f"/api/sites/{self.sid}/magazzino/501", json={"installatore": "5"}).status_code, 400)

        # scheda completa: specifiche e installatore nello stesso meta_data
        r = self.c.put(f"/api/sites/{self.sid}/magazzino/500/scheda",
                       json={"installatore": "", "specifiche": [{"nome": "Potenza", "valore": "24 kW"}]})
        self.assertEqual(r.status_code, 200, r.text)
        chiavi = {m["key"]: m["value"] for m in self.woo.ultimo_put()["meta_data"]}
        self.assertEqual(chiavi[wc_rest.META_INSTALLATORE], "")
        self.assertIn(wc_rest.TD_SPECS_META_KEY, chiavi)
        self.assertEqual(self.stato(iid).installer_price, "")

        # negozio spento: niente meta_data nell'elenco e l'installatore si ignora
        self.acceso(False)
        self.c.get(f"/api/sites/{self.sid}/magazzino")
        lista = next(c for c in reversed(self.woo.chiamate) if c[1] == "/products" and "page" in c[2])
        self.assertNotIn("meta_data", lista[2]["_fields"])
        r = self.c.patch(f"/api/sites/{self.sid}/magazzino/500", json={"installatore": "50"})
        self.assertEqual(r.json()["cambiato"], False)

    def test_6_la_riga_notturna_lo_riprende(self):
        self.riga(regular_price="99.00", sale_price="89.00", installer_price="80.00")
        db = SessionLocal()
        dati = scheduler.dati_del_cliente(db, self.sid, [EAN])
        db.close()
        self.assertEqual(dati[EAN]["installer_price"], "80.00")


if __name__ == "__main__":
    unittest.main()
