"""Tests for the FatSecret integration layer (app/services/fatsecret.py).

Ağ YOK: HTTP katmanı (_fs_get/_fs_post) ve arama (_fs_search_foods) monkeypatch
ile taklit edilir. Sabitlenenler: OAuth token önbelleği/yenilemesi, açıklama
ayrıştırma, porsiyon normalizasyonu (sentetik 100g + bulk işaretleme), alaka +
kategori kapısı ve in-process besin önbelleklerinin FIFO tavanı.

    python -m pytest tests/test_fatsecret.py -v
"""
import time

import pytest
import requests

from app.services import fatsecret, foodcache
from app.services.fatsecret import (
    _get_fatsecret_token,
    _is_per_serving,
    _normalize_servings,
    _parse_fatsecret_desc,
)


class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


def test_http_helpers_use_shared_retrying_session(monkeypatch):
    sessions = []

    class _Session:
        def __init__(self):
            self.adapters = {}
            self.calls = []
            sessions.append(self)

        def mount(self, prefix, adapter):
            self.adapters[prefix] = adapter

        def get(self, url, **kwargs):
            self.calls.append(("GET", url, kwargs))
            return _Resp({"ok": True})

        def post(self, url, **kwargs):
            self.calls.append(("POST", url, kwargs))
            return _Resp({"ok": True})

    monkeypatch.setattr(fatsecret.http_requests_lib, "Session", _Session)
    monkeypatch.setattr(fatsecret, "_fs_session", None, raising=False)

    fatsecret._fs_get("https://fatsecret.invalid/get")
    fatsecret._fs_post("https://fatsecret.invalid/post")

    assert len(sessions) == 1
    session = sessions[0]
    assert [c[0] for c in session.calls] == ["GET", "POST"]
    assert session.calls[0][2]["timeout"] == 10
    assert session.adapters["https://"].max_retries.total == 2
    assert 503 in session.adapters["https://"].max_retries.status_forcelist


@pytest.fixture(autouse=True)
def _reset_token_cache():
    fatsecret._fs_token_cache.update({"token": None, "expires_at": 0})
    yield
    fatsecret._fs_token_cache.update({"token": None, "expires_at": 0})


# ---------------------------------------------------------------------------
# OAuth token — önbellek, yenileme, eksik kimlik bilgisi.
# ---------------------------------------------------------------------------

def test_token_requires_credentials(monkeypatch):
    monkeypatch.delenv("FATSECRET_CLIENT_ID", raising=False)
    monkeypatch.delenv("FATSECRET_CLIENT_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="FATSECRET_CLIENT_ID"):
        _get_fatsecret_token()


def test_token_fetched_then_cached(monkeypatch):
    monkeypatch.setenv("FATSECRET_CLIENT_ID", "cid")
    monkeypatch.setenv("FATSECRET_CLIENT_SECRET", "csecret")
    calls = []

    def fake_post(url, **kwargs):
        calls.append(kwargs)
        return _Resp({"access_token": "tok1", "expires_in": 3600})

    monkeypatch.setattr(fatsecret, "_fs_post", fake_post)

    assert _get_fatsecret_token() == "tok1"
    assert calls[0]["auth"] == ("cid", "csecret")
    assert calls[0]["data"]["grant_type"] == "client_credentials"
    # Sabit "basic" kapsamı barkod aramasını (scope "barcode") dışlıyordu;
    # kapsam gönderilmezse FatSecret istemcinin tüm yetkili kapsamlarını verir.
    assert "scope" not in calls[0]["data"]

    assert _get_fatsecret_token() == "tok1"  # ikinci çağrı önbellekten
    assert len(calls) == 1


def test_token_refreshed_near_expiry(monkeypatch):
    monkeypatch.setenv("FATSECRET_CLIENT_ID", "cid")
    monkeypatch.setenv("FATSECRET_CLIENT_SECRET", "csecret")
    # 60 saniyelik tampon içinde kalan token yenilenmeli.
    fatsecret._fs_token_cache.update({"token": "eski", "expires_at": time.time() + 30})
    monkeypatch.setattr(fatsecret, "_fs_post",
                        lambda url, **kw: _Resp({"access_token": "yeni", "expires_in": 3600}))
    assert _get_fatsecret_token() == "yeni"


def test_token_http_error_propagates(monkeypatch):
    monkeypatch.setenv("FATSECRET_CLIENT_ID", "cid")
    monkeypatch.setenv("FATSECRET_CLIENT_SECRET", "csecret")
    monkeypatch.setattr(fatsecret, "_fs_post", lambda url, **kw: _Resp({}, status=401))
    with pytest.raises(requests.HTTPError):
        _get_fatsecret_token()


def test_token_error_payload_raises_and_leaves_cache_unset(monkeypatch):
    # 200 + OAuth hata yükü ({"error": ...}): data["access_token"] ham KeyError yerine
    # açık RuntimeError; önbellek kirletilmemeli (F1.4).
    monkeypatch.setenv("FATSECRET_CLIENT_ID", "cid")
    monkeypatch.setenv("FATSECRET_CLIENT_SECRET", "csecret")
    monkeypatch.setattr(fatsecret, "_fs_post",
                        lambda url, **kw: _Resp({"error": "invalid_client"}))
    with pytest.raises(RuntimeError, match="FatSecret token alınamadı"):
        _get_fatsecret_token()
    assert fatsecret._fs_token_cache["token"] is None


def test_token_missing_access_token_raises(monkeypatch):
    monkeypatch.setenv("FATSECRET_CLIENT_ID", "cid")
    monkeypatch.setenv("FATSECRET_CLIENT_SECRET", "csecret")
    monkeypatch.setattr(fatsecret, "_fs_post", lambda url, **kw: _Resp({"expires_in": 3600}))
    with pytest.raises(RuntimeError, match="FatSecret token alınamadı"):
        _get_fatsecret_token()
    assert fatsecret._fs_token_cache["token"] is None


# ---------------------------------------------------------------------------
# food_description ayrıştırma
# ---------------------------------------------------------------------------

def test_parse_desc_typical_entry():
    parsed = _parse_fatsecret_desc(
        "Per 100g - Calories: 89kcal | Fat: 0.30g | Carbs: 23.00g | Protein: 1.10g")
    assert parsed == {"serving": "Per 100g", "calories": 89.0,
                      "fat": 0.3, "carbs": 23.0, "protein": 1.1}


def test_parse_desc_comma_decimals():
    parsed = _parse_fatsecret_desc("Per 100g - Calories: 89kcal | Fat: 0,30g")
    assert parsed["fat"] == 0.3


def test_parse_desc_without_serving_segment():
    parsed = _parse_fatsecret_desc("Calories: 100kcal | Fat: 1g")
    assert "serving" not in parsed
    assert parsed["calories"] == 100.0


def test_parse_desc_garbage_returns_none():
    assert _parse_fatsecret_desc("") is None
    assert _parse_fatsecret_desc(None) is None
    assert _parse_fatsecret_desc("tamamen alakasız metin") is None


# ---------------------------------------------------------------------------
# _is_per_serving
# ---------------------------------------------------------------------------

def test_is_per_serving_classification():
    assert _is_per_serving("Per 100g") is False
    assert _is_per_serving("per 100 g") is False
    assert _is_per_serving("Per 1 serving") is True
    assert _is_per_serving("Per 1 cup") is True
    assert _is_per_serving("1 porsiyon") is True
    assert _is_per_serving("") is False
    assert _is_per_serving(None) is False


# ---------------------------------------------------------------------------
# Porsiyon normalizasyonu — sentetik 100g + bulk işaretleme/sıralama.
# ---------------------------------------------------------------------------

def _serving(amount, calories, sid="s", desc=None):
    return {"serving_id": sid, "serving_description": desc or f"{amount} g",
            "metric_serving_amount": amount, "metric_serving_unit": "g",
            "calories": calories, "protein": 10.0, "carbs": 20.0, "fat": 5.0}


def test_normalize_keeps_real_100g_and_sinks_bulk():
    results = _normalize_servings([
        _serving(800, 1600, "bulk"),   # tüm tarif
        _serving(100, 200, "yuz"),
        _serving(250, 500, "tek"),
    ])
    assert [r["serving_id"] for r in results] == ["tek", "yuz", "bulk"]
    assert [r["is_bulk"] for r in results] == [False, False, True]
    assert not any(r["serving_id"] == "100g_calc" for r in results)  # sentetik eklenmedi


def test_normalize_derives_synthetic_100g_from_sane_donor():
    results = _normalize_servings([
        _serving(200, 440, "tek"),
        _serving(600, 1320, "bulk"),  # bulk donor OLMAMALI
    ])
    synthetic = next(r for r in results if r["serving_id"] == "100g_calc")
    assert synthetic["calories"] == 220.0  # 440 * (100/200)
    assert synthetic["is_bulk"] is False
    assert results[-1]["serving_id"] == "bulk"  # bulk en sonda


def test_normalize_falls_back_to_bulk_donor_when_no_sane_serving():
    results = _normalize_servings([_serving(1000, 2000, "dev")])
    synthetic = next(r for r in results if r["serving_id"] == "100g_calc")
    assert synthetic["calories"] == 200.0


# ---------------------------------------------------------------------------
# Alaka + kategori kapısı (menü makro hattı)
# ---------------------------------------------------------------------------

def test_relevant_candidates_fall_through_to_english_query(monkeypatch):
    # Ham Türkçe sorguya gelen alakasız jenerik elenir; İngilizce pass kazanır.
    responses = {
        "Izgara Tavuk": [{"food_name": "Potato Chips"}],
        "grilled chicken": [{"food_name": "Grilled Chicken"}],
    }
    monkeypatch.setattr(fatsecret, "_fs_search_foods", lambda q, token: responses.get(q, []))
    found = fatsecret._fs_relevant_candidates("Izgara Tavuk", "grilled chicken", "tok")
    assert [f["food_name"] for f in found] == ["Grilled Chicken"]


def test_relevant_candidates_category_gate_blocks_cocktail_pizza(monkeypatch):
    # 'Pizzalar' kategorisindeki 'Margarita' kokteyle değil pizzaya eşleşmeli.
    responses = {
        "Margarita": [{"food_name": "Margarita"}],  # kokteyl — tür kapısı eler
        "margherita pizza": [{"food_name": "Margherita Pizza"}],
    }
    monkeypatch.setattr(fatsecret, "_fs_search_foods", lambda q, token: responses.get(q, []))
    found = fatsecret._fs_relevant_candidates("Margarita", "margherita pizza", "tok",
                                              category="Pizzalar")
    assert [f["food_name"] for f in found] == ["Margherita Pizza"]


def test_relevant_candidates_empty_when_nothing_matches(monkeypatch):
    monkeypatch.setattr(fatsecret, "_fs_search_foods",
                        lambda q, token: [{"food_name": "Soy Nuts"}])
    assert fatsecret._fs_relevant_candidates("Bonfile", "tenderloin steak", "tok") == []


# ---------------------------------------------------------------------------
# foods.search sonuç hattı — sağlık kontrolü ve Generic-önce sıralama.
# FD-3: only an approved vocabulary term is ever searched, so these
# characterization tests use approved terms (the payload decides the result).
# ---------------------------------------------------------------------------

def test_food_search_filters_implausible_and_sorts_generic_first(monkeypatch):
    monkeypatch.setattr(fatsecret, "_get_fatsecret_token", lambda: "tok")
    payload = {"foods": {"food": [
        {"food_name": "Branded Banana", "food_id": "1", "food_type": "Brand",
         "food_description": "Per 100g - Calories: 95kcal | Fat: 0.4g | Carbs: 24g | Protein: 1.2g"},
        {"food_name": "Banana", "food_id": "2", "food_type": "Generic",
         "food_description": "Per 100g - Calories: 89kcal | Fat: 0.3g | Carbs: 23g | Protein: 1.1g"},
        {"food_name": "Impossible Bar", "food_id": "3", "food_type": "Brand",
         # 100g başına 1500 kcal fiziksel olarak imkânsız → elenmeli
         "food_description": "Per 100g - Calories: 1500kcal | Fat: 10g | Carbs: 10g | Protein: 10g"},
    ]}}
    monkeypatch.setattr(fatsecret, "_fs_get", lambda url, **kw: _Resp(payload))

    results = fatsecret._food_search_fatsecret("banana")
    assert [r["name"] for r in results] == ["Banana", "Branded Banana"]  # Generic önce
    assert results[0]["per_100g"]["calories"] == 89.0
    assert results[0]["per_100g"] is not results[0]["macros"]  # önbellek referans paylaşımı yok


def _per_serving_payload(name="Karışık Izgara", fid="9"):
    return {"foods": {"food": [
        {"food_name": name, "food_id": fid, "food_type": "Generic",
         "food_description": "Per 1 serving - Calories: 500kcal | Fat: 20g | Carbs: 40g | Protein: 30g"},
    ]}}


def test_food_search_skips_caching_low_confidence_fallback_weight(app, monkeypatch):
    # Per-serving girdi + servis ağırlığı LLM tahmini DEĞİL fallback ise (#13):
    # ~2.3× şişebilen per-100g değeri ÖNBELLEĞE YAZILMAMALI (gelecekteki aramaları
    # zehirlememeli). Sonuç yine de bu istek için döner.
    foodcache._macro_cache["per_100g"].clear()
    monkeypatch.setattr(fatsecret, "_get_fatsecret_token", lambda: "tok")
    monkeypatch.setattr(fatsecret, "_fs_get", lambda url, **kw: _Resp(_per_serving_payload()))
    # Ağırlık LLM'i fallback'e düşsün (gerçek tahmin yok) → düşük güvenli.
    monkeypatch.setattr(fatsecret, "_estimate_serving_weights_llm",
                        lambda items, return_fallbacks=False: ({items[0]: 150.0}, set(items)))

    results = fatsecret._food_search_fatsecret("chicken")
    assert results and results[0]["name"] == "Karışık Izgara"     # istek için yine döner
    assert "Karışık Izgara" not in foodcache._macro_cache["per_100g"]  # önbelleğe yazılmadı


def test_food_search_never_caches_provider_macros(app, monkeypatch):
    # Reliable or not, provider macros stay out of the shared cache (Terms 1.5).
    foodcache._macro_cache["per_100g"].clear()
    monkeypatch.setattr(fatsecret, "_get_fatsecret_token", lambda: "tok")
    monkeypatch.setattr(fatsecret, "_fs_get", lambda url, **kw: _Resp(_per_serving_payload()))
    monkeypatch.setattr(fatsecret, "_estimate_serving_weights_llm",
                        lambda items, return_fallbacks=False: ({items[0]: 350.0}, set()))  # boş fallback

    results = fatsecret._food_search_fatsecret("chicken")
    assert results and results[0]["name"] == "Karışık Izgara"
    assert "Karışık Izgara" not in foodcache._macro_cache["per_100g"]


def test_food_search_error_payload_returns_none(monkeypatch):
    monkeypatch.setattr(fatsecret, "_get_fatsecret_token", lambda: "tok")
    monkeypatch.setattr(fatsecret, "_fs_get",
                        lambda url, **kw: _Resp({"error": {"code": 13, "message": "rate limit"}}))
    assert fatsecret._food_search_fatsecret("banana") is None


def test_food_search_token_failure_returns_none(monkeypatch):
    def boom():
        raise RuntimeError("no creds")
    monkeypatch.setattr(fatsecret, "_get_fatsecret_token", boom)
    assert fatsecret._food_search_fatsecret("banana") is None


# ---------------------------------------------------------------------------
# In-process besin önbellekleri — FIFO tavanı (bellek-DoS koruması).
# ---------------------------------------------------------------------------

def test_macro_cache_skips_zero_calories_and_caps_size():
    # Önbellek artık baz (per_100g / per_serving) bazında ayrı namespace tutar;
    # FIFO tavanı her namespace için ayrı işler.
    cache = foodcache._macro_cache.setdefault("per_serving", {})
    cache.clear()
    foodcache._cache_macros({"sifir": {"calories": 0}}, basis="per_serving")
    assert "sifir" not in cache

    for i in range(foodcache._MACRO_CACHE_MAX):
        foodcache._cache_macros({f"yemek{i}": {"calories": 100}}, basis="per_serving")
    foodcache._cache_macros({"taze": {"calories": 100}}, basis="per_serving")
    assert len(cache) == foodcache._MACRO_CACHE_MAX
    assert "yemek0" not in cache  # en eski düştü
    assert "taze" in cache
    cache.clear()


def test_macro_cache_defensive_copy_isolates_mutations():
    # Önbellek makro sözlüklerini REFERANSLA değil kopyayla tutmalı (#12): ne
    # üreticinin sonradan map'i mutasyonu ne de tüketicinin döndürülen sözlüğü
    # mutasyonu önbelleği bozmamalı.
    cache = foodcache._macro_cache.setdefault("per_serving", {})
    cache.clear()

    source = {"calories": 100, "protein": 10}
    foodcache._cache_macros({"tavuk": source}, basis="per_serving")
    source["calories"] = 999  # üretici sonradan mutasyon → önbellek etkilenmemeli

    hits, _ = foodcache._get_cached_macros(["tavuk"], basis="per_serving")
    assert hits["tavuk"]["calories"] == 100

    hits["tavuk"]["calories"] = -1  # tüketici döndürüleni mutasyon → önbellek bozulmamalı
    again, _ = foodcache._get_cached_macros(["tavuk"], basis="per_serving")
    assert again["tavuk"]["calories"] == 100
    cache.clear()


def test_food_id_cache_normalizes_and_caps():
    foodcache._food_id_cache.clear()
    foodcache._cache_food_id("Muz", "42")
    assert foodcache._food_id_cache[foodcache._food_id_key("muz")] == "42"
    foodcache._cache_food_id("", "42")
    foodcache._cache_food_id("elma", "")
    assert len(foodcache._food_id_cache) == 1

    for i in range(foodcache._FOOD_ID_CACHE_MAX):
        foodcache._cache_food_id(f"yemek{i}", str(i))
    assert len(foodcache._food_id_cache) == foodcache._FOOD_ID_CACHE_MAX
    foodcache._food_id_cache.clear()


# ---------------------------------------------------------------------------
# _fs_search_foods — tek arama çağrısı; hata/biçim toleransı (ağ yok).
# ---------------------------------------------------------------------------

def test_fs_search_foods_normalizes_single_dict_to_list(monkeypatch):
    # FatSecret tek sonuçta 'food' alanını liste yerine TEK dict döndürebilir.
    payload = {"foods": {"food": {"food_name": "Banana", "food_id": "9"}}}
    monkeypatch.setattr(fatsecret, "_fs_get", lambda url, **kw: _Resp(payload))
    foods = fatsecret._fs_search_foods("banana", "tok")
    assert foods == [{"food_name": "Banana", "food_id": "9"}]


def test_fs_search_foods_error_payload_returns_empty(monkeypatch):
    monkeypatch.setattr(fatsecret, "_fs_get",
                        lambda url, **kw: _Resp({"error": {"code": 13, "message": "rate"}}))
    assert fatsecret._fs_search_foods("x", "tok") == []


def test_fs_search_foods_no_results_returns_empty(monkeypatch):
    monkeypatch.setattr(fatsecret, "_fs_get", lambda url, **kw: _Resp({"foods": {}}))
    assert fatsecret._fs_search_foods("x", "tok") == []


def test_fs_search_foods_exception_returns_empty(app):
    # current_app.logger.warning erişimi için app context gerekir; _fs_get gerçekten
    # ağ'a çıkmaya çalışıp (host unroutable) patlar → [] döner, sessizce yutulur.
    with app.app_context():
        assert fatsecret._fs_search_foods("x", "tok") == []


# ---------------------------------------------------------------------------
# _food_search_static — yerleşik son-çare veritabanı.
# ---------------------------------------------------------------------------

def test_static_search_matches_substring_both_directions():
    # Sorgu anahtarı içerir ('tavuklu' ⊃ 'tavuk') ya da anahtar sorguyu içerir.
    results = fatsecret._food_search_static("tavuklu sandviç")
    assert results and all(r["per_100g"]["calories"] > 0 for r in results)
    assert all(r["is_per_serving"] is False for r in results)
    assert results[0]["serving"] == "Per 100g"


def test_static_search_no_match_returns_empty():
    assert fatsecret._food_search_static("kuantum köpüğü") == []


def test_static_search_short_key_no_false_substring(monkeypatch):
    # A3: kısa anahtar 'bal' (bal/honey) ile 'balık' (fish) birbirine sızmamalı.
    bal = fatsecret._food_search_static("bal")
    assert bal and all("Bal" == r["name"] for r in bal)          # yalnızca honey
    balik = fatsecret._food_search_static("balık ızgara")
    assert balik and all("Bal" != r["name"] for r in balik)      # honey YOK, fish var


def test_static_search_caps_results_at_eight(monkeypatch):
    many = [{"name": f"X{i}", "calories": 100, "protein": 1, "carbs": 1, "fat": 1}
            for i in range(20)]
    monkeypatch.setitem(fatsecret._STATIC_FOODS, "zzfake", many)
    results = fatsecret._food_search_static("zzfake")
    assert len(results) == 8  # matches[:8]


# ---------------------------------------------------------------------------
# _food_search_fatsecret — per-serving makroyu per-100g'ye ölçekleme.
# ---------------------------------------------------------------------------

def test_food_search_scales_per_serving_to_100g(monkeypatch):
    monkeypatch.setattr(fatsecret, "_get_fatsecret_token", lambda: "tok")
    payload = {"foods": {"food": [{
        "food_name": "Tabak Pilav", "food_id": "77", "food_type": "Generic",
        "food_description": "Per 1 serving - Calories: 300kcal | Fat: 6g | Carbs: 50g | Protein: 8g",
    }]}}
    monkeypatch.setattr(fatsecret, "_fs_get", lambda url, **kw: _Resp(payload))
    # 200g'lik GERÇEK bir LLM tahmini (fallback DEĞİL) → ölçek = 100/200 = 0.5.
    monkeypatch.setattr(fatsecret, "_estimate_serving_weights_llm",
                        lambda names, return_fallbacks=False: ({"Tabak Pilav": 200.0}, set()))

    results = fatsecret._food_search_fatsecret("rice pilaf")
    r = results[0]
    assert r["is_per_serving"] is True
    assert r["macros"]["calories"] == 300.0          # porsiyon başına ham değer
    assert r["per_100g"]["calories"] == 150.0        # 300 * 0.5 → 100g'ye ölçeklendi
    assert r["per_100g"]["carbs"] == 25.0


def test_food_search_batches_serving_weight_estimates(monkeypatch):
    monkeypatch.setattr(fatsecret, "_get_fatsecret_token", lambda: "tok")
    foods = [{
        "food_name": name, "food_id": str(index), "food_type": "Generic",
        "food_description": (
            "Per 1 serving - Calories: 300kcal | Fat: 6g | "
            "Carbs: 50g | Protein: 8g"),
    } for index, name in enumerate(("Pilav", "Çorba", "Pilav"), 1)]
    monkeypatch.setattr(
        fatsecret, "_fs_get", lambda url, **kw: _Resp({"foods": {"food": foods}}))
    calls = []

    def estimate(names, return_fallbacks=False):
        calls.append(list(names))
        return ({"Pilav": 200.0, "Çorba": 300.0}, set())

    monkeypatch.setattr(fatsecret, "_estimate_serving_weights_llm", estimate)
    results = fatsecret._food_search_fatsecret("chicken")

    assert calls == [["Pilav", "Çorba"]]
    assert [r["per_100g"]["calories"] for r in results] == [150.0, 100.0, 150.0]


# Dormant provider behavior; default-closed V1 is tested separately.
from pytest import fixture as _fixture


@_fixture(autouse=True)
def _dormant_food_search(food_search_reopened):
    pass
