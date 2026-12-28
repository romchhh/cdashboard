"""Магазинні назви, які раніше зривали збіг: URL-id, 3Luronic, Rinse, Glacé, AG Skin."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cosmyparser"))

import cosmy_parse as cp  # noqa: E402


def _score(query: str, title: str, url: str = "") -> float:
    product = cp.finalize_product(
        {
            "title": title,
            "price": 1000,
            "url": url or "https://shop.example/p",
            "options": [],
            "spf": cp.extract_specs(title)["spf"],
            "volume_match": "unknown",
        },
        query,
    )
    return cp.candidate_score(query, product, trust_brand_context=True)


def setup_module():
    for brand in (
        "iS Clinical",
        "Christina",
        "Mediceuticals",
        "Rare Paris",
        "Janeke",
        "AG Skin Dermocosmetics",
        "Rated Green",
        "Medicube",
        "Medik8",
        "Instytutum",
        "Needly",
    ):
        cp.register_brand(brand)


def test_shop_catalog_suffix_in_url_is_not_strength():
    query = "Instytutum HydraFusion Hydrating Gel Cream Next-Gen Зволожувальний гель-крем з 4 типами гіалуронової кислоти"
    title = "Зволожувальний гель-крем з гіалуроновою кислотою INSTYTUTUM HydraFusion Hydrating Gel Cream"
    url = "https://kosmetolog.ua/ua/products/118048-1-uvlazhniaiushchyi-hel-krem-s-hyaluronovoi-kyslotoi-instytutum-hydrafusion-hydrating-gel-cream-next-gen-50-ml/"
    assert _score(query, title, url) >= 0.58
    needly = "Needly Azelaic Acid 12 Ceramide Cream Відновлювальний крем для обличчя з 12% азелаїнової кислоти"
    assert _score(
        needly,
        "Needly 30 ml Відновлювальний крем з 12% азелаїнової кислоти та церамідами",
        "https://vbeauty.com.ua/needly-30-ml-vidnovliuvalnyi-krem-z-12-azelainovoi-kysloty-ta-tseramidamy.html",
    ) >= 0.58


def test_url_product_id_does_not_zero_exact_title():
    query = "iS Clinical Youth Eye Complex Крем для догляду навколо очей 104942-2233 15g"
    title = "iS Clinical Youth Eye Complex Крем для догляду навколо очей, що омолоджує"
    assert _score(query, title, "https://amoris.com.ua/ua/product/3125") >= 0.58
    assert _score(
        query,
        "Антивіковий багатофункціональний крем для шкіри навколо очей IS CLINICAL Youth Eye Complex 15 г",
        "https://kosmetolog.ua/ua/products/108354-antyvozrastnoi-mnohofunktsyonalnyi-krem-dlia-kozhy-vokruh-hlaz-is-clinical-youth-eye-complex-15-h/",
    ) >= 0.58
    assert _score(
        "Rated Green Real Shea Nourishing Shampoo Поживний шампунь з маслом ши 101907-9405 400ml",
        "Живильний шампунь з маслом ши Rated Green Real Shea Nourishing Shampoo",
        "https://divineskin.com.ua/zhyvylnyi-shampun-z-maslom-shy-rated-green-real-shea-nourishing-shampoo-s-001.html",
    ) >= 0.58


def test_real_model_numbers_still_conflict():
    assert _score("Depot No. 101 Shampoo", "Depot No. 100 Shampoo") < 0.58
    assert _score(
        "Medicube One Day Exosome Shot Pore Ampoule 2000 Сироватка",
        "Medicube One Day Exosome Shot Pore Ampoule 7500",
    ) < 0.58
    assert _score("Medik8 Crystal Retinal 24", "Medik8 Crystal Retinal 20") < 0.58


def test_luronic_three_is_not_strength():
    query = "Christina Forever Young 3Luronic Serum 3-гіалуронова сироватка для обличчя 105063"
    assert cp.strength_keys(query) == set()
    assert _score(query, "Christina Forever Young 3Luronic Serum", "https://amoris.com.ua/ua/product/15929") >= 0.58
    assert _score("Medik8 Crystal Retinal 24", "Medik8 Crystal Retinal 0,24%") >= 0.58
    assert _score(
        "Image Skincare I Enhance 25% Hyaluronic Acid Facial Enhancer Концентрат Гіалуронова кислота 104763",
        "Концентрат Гіалуронова кислота IMAGE Skincare I ENHANCE 25 Hyaluronic Facial Enhancer",
        "https://bonvivant.ua/ua-image-skincare-i-enhance-hyaluronic-facial-enhancer/",
    ) >= 0.58
    cp.register_brand("Cuskin")
    assert _score(
        "Cuskin Dual Activator Retinol 0.3% Bakuchiol 0.75% Сироватка з ретинолом 0,3%",
        "CU SKIN Сироватка з ретинолом та бакучіолом",
        "https://beaut.ua/product/skincare/syrovatka-z-retynolom-03-ta-bakuchiolom-075-cuskin-dual-activator-retinol-30ml/",
    ) >= 0.58


def test_shop_synonyms_rinse_therapy_glace():
    assert _score(
        "Mediceuticals Healthy Hair Solutions Final Finish Conditioner Поживний кондиціонер 104141-7595 250ml",
        "Mediceuticals Final Finish Rinse 250ml Кондиціонер для волосся",
    ) >= 0.58
    assert _score(
        "Mediceuticals Healthy Hair Solutions Moist-Cyte Conditioner Зволожуючий кондиціонер 104140-7593 250ml",
        "Mediceuticals Moist-Cyte Therapy 250ml Кондиціонер для волосся",
    ) >= 0.58
    assert _score(
        "Mediceuticals Healthy Hair Solutions Moist-Cyte Conditioner Зволожуючий кондиціонер 104140-7593 250ml",
        "Mediceuticals Final Finish Rinse 250ml Кондиціонер для волосся",
    ) < 0.58
    assert _score(
        "Rare Paris Carbone Glace Ecological Cellulose Facial Mask Чорна тканинна маска 102649-6950 1шт",
        "Очищувальна маска для обличчя з гамамелісом та екстрактом мальви RARE Paris Carbone Glacé",
        "https://femi.in.ua/cosmetics/rare-paris/paris-carbone-glac-purifying-face-mask/",
    ) >= 0.58


def test_janeke_mini_brush_matches_folding_mirror_brush():
    query = "Janeke Gold Folding Mirror Brush Міні-гребінець із дзеркалом золотий 107965"
    assert _score(query, "Janeke Folding Hair-Brush With Mirror Gold") >= 0.58
    assert _score(query, "Janeke Folding Hair-Brush With Mirror Silver") < 0.58


def test_ag_skin_short_brand_and_smart_c_serum():
    query = "AG Skin Dermocosmetics AG Skin 3 Types Of Vitamin C Face Serum Сироватка з трьома видами вітаміну C 112112"
    assert cp.strength_keys(query) == set()
    assert cp.brand_matches(query, "AG Skin Smart C Face Serum")
    assert _score(query, "AG SKIN Smart C Face Serum 30 ml") >= 0.58
    assert _score(query, "AG Skin Smart C Face Cream") < 0.58
    variants = " | ".join(cp.query_variants(query))
    assert "ag skin smart c face serum" in variants
