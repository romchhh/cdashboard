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
        "Colorescience",
        "Rituals",
        "SesDerma",
        "Tangle Teezer",
        "Biodance",
        "Envie",
        "Keune",
        "MON MOU",
        "Moroccanoil",
        "BABOR",
        "Dr. Ceuracle",
        "Renew",
        "Orising",
        "Joico",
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


def test_feed_typos_trademarks_and_sibling_lines():
    cp.register_brand("Colorescience")
    cp.register_brand("Rituals")
    cp.register_brand("SesDerma")
    cp.register_brand("Tangle Teezer")
    cp.register_brand("Biodance")
    assert "protm" not in cp.latin_product_name("Colorescience Barrier Pro™ 1-Step Cleanser").lower()
    assert _score(
        "Colorescience Barrier Pro™ 1-Step Cleanser Гель для вмивання з пробіотиками 107773-87 30ml",
        "Colorescience Barrier Pro 1-Step Cleanser Гель для глибокого очищення шкіри з пробіотиками",
    ) >= 0.64
    assert _score(
        "Colorescience Even Up Clinical Pigment Perfector Крем-коректор проти пігментних плям 100734",
        "Крем для пігментних плям Colorescience Even Up Clinical Pigment Perfector SPF50 30mL",
    ) >= 0.64
    assert _score(
        "Colorescience Colorescince All Calm Крем для усунення почервонінь 100732",
        "Colorescience All Calm Clinical Redness Corrector Cream",
    ) >= 0.58
    assert "colorescience calming perfector" in cp.query_variants(
        "Colorescience Calming Rerfector Заспокійливий крем-перфектор SPF 20 100757"
    )
    assert _score(
        "Colorescience Natural Finish Pressed Foundation Пресована пудра SPF 20 Light Ivory-Світло-кремовий",
        "Colorescience Natural Finish Pressed Foundation SPF 20 Пресована пудра для обличчя",
    ) >= 0.64
    assert _score(
        "Colorescience Natural Finish Pressed Foundation Light Beige-Світло-бежевий",
        "Colorescience Natural Finish Pressed Foundation Light Ivory",
    ) < 0.58
    assert _score(
        "Rituals The Ritual of Hammam Foaming Shower Gel Пінка для душа",
        "Гель-пінка для душа Rituals The Ritual of Ayurveda Foaming Shower Gel",
    ) < 0.58
    assert _score(
        "Rituals Uukumwe Creamy Foaming Shower Gel Кремова гель-піна для душу",
        "Rituals Uukumwe Creamy Foaming Shower Gel",
    ) >= 0.58
    assert _score(
        "SesDerma Ferulac Antioxidant Facial Cream Антиоксидантний крем",
        "Антиоксидантний крем для обличчя Sesderma Mediderma Antioxidant Facial Cream",
    ) < 0.58
    assert _score(
        "Sesderma Hidraderm Hyal 5 Liposomal Serum Ультразволожуюча сироватка",
        "Сироватка для обличчя Sesderma C-Vit 5 Liposome Serum 30 мл",
    ) < 0.58
    assert _score(
        "Tangle Teezer The Ultimate Detangler Fine & Fragile Hypnotic Heather",
        "Tangle Teezer The Wet Detangler Fine & Fragile Hypnotic Heather",
    ) < 0.58
    assert _score(
        "Biodance Bio-Collagen Real Deep Mask Набір колагенових гідрогелевих масок",
        "Колагенова гідрогелева маска Biodance Bio-Collagen Real Deep Mask",
    ) < 0.58
    assert _score(
        "SesDerma Celulex Anti-Cellulite Gel Антицелюлітний гель",
        "SESDERMA CELULEX Anti-Cellulite Gel Отзывов (0) 1200.00 грн",
    ) >= 0.58
    assert _score(
        "Colorescience Sunforgettable Total Protection Body Shield Сонцезахисний крем для тіла SPF 50",
        "Colorescience Сонцезахисний крем для обличчя SPF 50",
        "https://skin-health.com.ua/sunforgettable-total-protection-face-shield-glow-ua/",
    ) < 0.58
    assert not cp.kinds_compatible(
        "Biodance Caviar PDRN Eye Cream Крем для шкіри навколо очей",
        "Гідрогелева маска Biodance Caviar PDRN Real Deep Mask",
    )


def test_other_week_form_color_and_line_conflicts():
    assert _score(
        "Envie Milk Luxury Mask Маска з молочними протеїнами 250ml",
        "Двофазний термозахисний спрей ENVIE Luxury Milk",
    ) < 0.58
    assert _score(
        "Envie Milk Luxury Mask Маска з молочними протеїнами 250ml",
        "Envie MILK LUXURY Маска з молочними протеїнами",
    ) >= 0.64
    assert _score(
        "Envie Milk Protein All in One Крем-термозахист 10 в 1",
        "Мус-крем Envie Milk Protein",
    ) < 0.58
    assert _score(
        "Envie Milk Protein All in One Крем-термозахист 10 в 1",
        "Крем-молочко для волосся 10в1 термозахисне Envie Luxury Milk Protein All in One, 250 ml",
    ) >= 0.64
    assert _score(
        "Keune Care Confident Curl Leave-In Coily 4А-4С Незмивний догляд для кучерявого волосся",
        "Незмивний крем для кучерявого волосся KEUNE Care Confident Curl Leave-In Coily 3A-4C 300 ml",
    ) < 0.58
    assert _score(
        "Keune Care Confident Curl Leave-In Coily 4А-4С Незмивний догляд для кучерявого волосся",
        "Keune Curl Leave-In Coily 4А-4С / Незмивний засіб для кучерявого волосся жорстке волосся",
    ) >= 0.58
    assert _score(
        "MON MOU Silk Large Scrunchie Sky Blue Об'ємна резинка для волосся блакитна",
        "Об’ємна резинка з натурального шовку Mon Mou Silk Large Scrunchie Blue",
    ) < 0.58
    assert _score(
        "MON MOU Silk Large Scrunchie Sky Blue Об'ємна резинка для волосся блакитна",
        "Mon Mou Silk Large Scrunchie Sky Blue - Об'ємна резинка для волосся блакитна",
    ) >= 0.64
    assert _score(
        "Moroccanoil Hydrating Conditioner Зволожуючий кондиціонер 250ml",
        "Moroccanoil Curl Enhancing Conditioner Кондиціонер для кучерявого волосся, 250 ml",
    ) < 0.58
    assert _score(
        "Moroccanoil Hydrating Conditioner Зволожуючий кондиціонер 250ml",
        "Moroccanoil Hydrating Conditioner - Зволожуючий кондиціонер",
    ) >= 0.64
    assert _score(
        "Babor Clean Formance Phyto Cream Заспокійливий крем",
        "Babor Doctor Babor Cleanformance Phyto CBD Cream Заспокійливий релакс-крем",
    ) >= 0.58
    assert _score(
        "Babor Clean Formance Phyto Cream Заспокійливий крем",
        "Doctor Babor Clean Formance Renewal Overnight Mask",
    ) < 0.58
    assert _score(
        "Dr.Ceuracle Cica Regen 70 Cream Крем з азіатською центелою",
        "Сонцезахисний веганський крем з центелою азіатською Dr.Ceuracle Cica Regen Vegan Sun SPF50+ PA++++, 50 мл",
    ) < 0.58
    assert _score(
        "Dr.Ceuracle Cica Regen 70 Cream Крем з азіатською центелою",
        "Dr.Ceuracle Cica Regen 70 Cream - Заспокійливий крем з центелою азіатською",
    ) >= 0.64
    assert _score(
        "Renew Propioguard Triple Active Day Cream Денний зволожуючий крем",
        "Крем Renew Propioguard Sunscreen Triple Active Day Cream",
    ) < 0.58
    assert _score(
        "Colorescience Even Up Clinical Pigment Perfector Крем-коректор",
        "Крем для пігментних плям Colorescience Even Up Clinical Pigment Perfector SPF50 30mL",
    ) >= 0.64
    assert _score(
        "Orising Lozione Tonica Deforforante al Lichene d'Islanda Фітоесенціальний лосьйон проти лупи",
        "Фітоесенціальний лосьйон проти випадання волосся Orising H.G. System",
    ) < 0.58
    assert _score(
        "Orising Есенціальна арганова олія для сухого волосся",
        "Органическое аргановое масло для волос Argan Oil Orising, 30 мл",
    ) >= 0.58
    assert _score(
        "Joico Defy Damage Kbond20 Power Masque Маска для пошкодженого волосся",
        "Маска для волосся Joico Defy Damage Protective Masque",
    ) < 0.58


def test_feed_article_and_omitted_collection_do_not_hide_same_sku():
    cp.register_brand("Sensilis")
    cp.register_brand("La Biosthetique")
    filler = "Зволожуюча сироватка для обличчя – Sensilis Hyaluronic Filler Serum 114666"
    assert "114666" not in cp.latin_product_name(filler)
    assert cp.query_variants(filler)[0].startswith("sensilis hyaluronic filler serum")
    assert "114666" in " | ".join(cp.query_variants(filler))
    assert _score(
        filler,
        "Сироватка-філлер Sensilis HYALURONIC [FILLER SERUM] 30mL",
    ) >= 0.64
    spray = "La Biosthetique Style Glossing Spray Спрей з мікророзпиленням для блиску волосся 112447"
    assert _score(
        spray,
        "La Biosthetique Glossing Spray Спрей с микрораспылением для блеска волос",
    ) >= 0.64
    assert _score(
        spray,
        "La Biosthetique Style Glossing Cream Крем для надання блиску волосся",
    ) < 0.58
    assert _score("Medik8 Crystal Retinal 24", "Medik8 Crystal Retinal 20") < 0.58
    assert _score("Depot No. 101 Shampoo", "Depot No. 100 Shampoo") < 0.58


def test_feed_article_does_not_replace_the_product_name():
    styler = "Keune Free Styler Лак для волосся 360° Freestyle 109573-9542 75ml"
    assert cp.latin_product_name(styler).lower().startswith("keune free styler")
    assert cp.query_variants(styler)[0].startswith("keune free styler")
    assert _score(styler, "Keune Free Styler Лак для волосся 360°Freestyle") >= 0.64
    other_volume = cp.finalize_product(
        {
            "title": "Keune Free Styler Лак для волосся 360°Freestyle 300ml",
            "price": 1000,
            "url": "https://shop.example/p",
            "options": [],
            "spf": None,
            "volume_match": "unknown",
        },
        styler,
    )
    assert other_volume["volume_match"] == "mismatch"

    case = (
        "Medicube AGE-R Booster Pro Head Case Силіконовий захисний чохол "
        "для пристрою AGE-R Booster Pro 114622-3121 Pink Bear"
    )
    assert "head case" in cp.latin_product_name(case).lower()
    assert "pink bear" not in cp.latin_product_name(case).lower()
    assert _score(case, "Чохол Medicube AGE-R Booster Pro Head Case Pink") >= 0.58
    assert _score(case, "Пристрій для догляду за обличчям Medicube AGE-R Booster Pro X2 (Pink)") < 0.58
    assert _score("Medicube AGE-R Booster Pro", "Чохол Medicube AGE-R Booster Pro Head Case Pink") < 0.58

    mousse = "Orising Фітоесенціальний мінералізуючий мус для волосся 003677"
    assert cp.query_variants(mousse)[0] != "orising"
    assert "мус" in cp.query_variants(mousse)[0] or "003677" in " | ".join(cp.query_variants(mousse))
    assert _score(mousse, "Фітоесенціальний мінералізуючий мус для волосся Orising Mousse") >= 0.64
    assert _score(mousse, "Фітоесенціальний лосьйон проти випадання волосся Orising H.G. System") < 0.58
