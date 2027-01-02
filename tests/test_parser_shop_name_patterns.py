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
        "L'anza",
        "Smart4derma",
        "Circadia",
        "Dr. Kadir",
        "Dr. Spiller",
        "Histolab",
        "Curaprox",
        "Elemis",
        "Mediceuticals",
        "Acnemy",
        "Image Skincare",
        "Histomer",
        "VT Cosmetics",
        "Academie",
        "Bali Body",
        "Thalgo",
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
    assert _score("Depot No. 101 Shampoo", "Depot No. 100 Shampoo") < 0.52
    assert _score(
        "Medicube One Day Exosome Shot Pore Ampoule 2000 Сироватка",
        "Medicube One Day Exosome Shot Pore Ampoule 7500",
    ) < 0.52
    assert _score("Medik8 Crystal Retinal 24", "Medik8 Crystal Retinal 20") < 0.52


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
    ) < 0.52
    assert _score(
        "Rare Paris Carbone Glace Ecological Cellulose Facial Mask Чорна тканинна маска 102649-6950 1шт",
        "Очищувальна маска для обличчя з гамамелісом та екстрактом мальви RARE Paris Carbone Glacé",
        "https://femi.in.ua/cosmetics/rare-paris/paris-carbone-glac-purifying-face-mask/",
    ) >= 0.58


def test_janeke_mini_brush_matches_folding_mirror_brush():
    query = "Janeke Gold Folding Mirror Brush Міні-гребінець із дзеркалом золотий 107965"
    assert _score(query, "Janeke Folding Hair-Brush With Mirror Gold") >= 0.58
    assert _score(query, "Janeke Folding Hair-Brush With Mirror Silver") < 0.52


def test_ag_skin_short_brand_and_smart_c_serum():
    query = "AG Skin Dermocosmetics AG Skin 3 Types Of Vitamin C Face Serum Сироватка з трьома видами вітаміну C 112112"
    assert cp.strength_keys(query) == set()
    assert cp.brand_matches(query, "AG Skin Smart C Face Serum")
    assert _score(query, "AG SKIN Smart C Face Serum 30 ml") >= 0.58
    assert _score(query, "AG Skin Smart C Face Cream") < 0.52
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
    ) < 0.52
    assert _score(
        "Rituals The Ritual of Hammam Foaming Shower Gel Пінка для душа",
        "Гель-пінка для душа Rituals The Ritual of Ayurveda Foaming Shower Gel",
    ) < 0.52
    assert _score(
        "Rituals Uukumwe Creamy Foaming Shower Gel Кремова гель-піна для душу",
        "Rituals Uukumwe Creamy Foaming Shower Gel",
    ) >= 0.58
    assert _score(
        "SesDerma Ferulac Antioxidant Facial Cream Антиоксидантний крем",
        "Антиоксидантний крем для обличчя Sesderma Mediderma Antioxidant Facial Cream",
    ) < 0.52
    assert _score(
        "Sesderma Hidraderm Hyal 5 Liposomal Serum Ультразволожуюча сироватка",
        "Сироватка для обличчя Sesderma C-Vit 5 Liposome Serum 30 мл",
    ) < 0.52
    assert _score(
        "Tangle Teezer The Ultimate Detangler Fine & Fragile Hypnotic Heather",
        "Tangle Teezer The Wet Detangler Fine & Fragile Hypnotic Heather",
    ) < 0.52
    assert _score(
        "Biodance Bio-Collagen Real Deep Mask Набір колагенових гідрогелевих масок",
        "Колагенова гідрогелева маска Biodance Bio-Collagen Real Deep Mask",
    ) < 0.52
    assert _score(
        "SesDerma Celulex Anti-Cellulite Gel Антицелюлітний гель",
        "SESDERMA CELULEX Anti-Cellulite Gel Отзывов (0) 1200.00 грн",
    ) >= 0.58
    assert _score(
        "Colorescience Sunforgettable Total Protection Body Shield Сонцезахисний крем для тіла SPF 50",
        "Colorescience Сонцезахисний крем для обличчя SPF 50",
        "https://skin-health.com.ua/sunforgettable-total-protection-face-shield-glow-ua/",
    ) < 0.52
    assert not cp.kinds_compatible(
        "Biodance Caviar PDRN Eye Cream Крем для шкіри навколо очей",
        "Гідрогелева маска Biodance Caviar PDRN Real Deep Mask",
    )


def test_other_week_form_color_and_line_conflicts():
    assert _score(
        "Envie Milk Luxury Mask Маска з молочними протеїнами 250ml",
        "Двофазний термозахисний спрей ENVIE Luxury Milk",
    ) < 0.52
    assert _score(
        "Envie Milk Luxury Mask Маска з молочними протеїнами 250ml",
        "Envie MILK LUXURY Маска з молочними протеїнами",
    ) >= 0.64
    assert _score(
        "Envie Milk Protein All in One Крем-термозахист 10 в 1",
        "Мус-крем Envie Milk Protein",
    ) < 0.52
    assert _score(
        "Envie Milk Protein All in One Крем-термозахист 10 в 1",
        "Крем-молочко для волосся 10в1 термозахисне Envie Luxury Milk Protein All in One, 250 ml",
    ) >= 0.64
    assert _score(
        "Keune Care Confident Curl Leave-In Coily 4А-4С Незмивний догляд для кучерявого волосся",
        "Незмивний крем для кучерявого волосся KEUNE Care Confident Curl Leave-In Coily 3A-4C 300 ml",
    ) < 0.52
    assert _score(
        "Keune Care Confident Curl Leave-In Coily 4А-4С Незмивний догляд для кучерявого волосся",
        "Keune Curl Leave-In Coily 4А-4С / Незмивний засіб для кучерявого волосся жорстке волосся",
    ) >= 0.58
    assert _score(
        "MON MOU Silk Large Scrunchie Sky Blue Об'ємна резинка для волосся блакитна",
        "Об’ємна резинка з натурального шовку Mon Mou Silk Large Scrunchie Blue",
    ) < 0.52
    assert _score(
        "MON MOU Silk Large Scrunchie Sky Blue Об'ємна резинка для волосся блакитна",
        "Mon Mou Silk Large Scrunchie Sky Blue - Об'ємна резинка для волосся блакитна",
    ) >= 0.64
    assert _score(
        "Moroccanoil Hydrating Conditioner Зволожуючий кондиціонер 250ml",
        "Moroccanoil Curl Enhancing Conditioner Кондиціонер для кучерявого волосся, 250 ml",
    ) < 0.52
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
    ) < 0.52
    assert _score(
        "Dr.Ceuracle Cica Regen 70 Cream Крем з азіатською центелою",
        "Сонцезахисний веганський крем з центелою азіатською Dr.Ceuracle Cica Regen Vegan Sun SPF50+ PA++++, 50 мл",
    ) < 0.52
    assert _score(
        "Dr.Ceuracle Cica Regen 70 Cream Крем з азіатською центелою",
        "Dr.Ceuracle Cica Regen 70 Cream - Заспокійливий крем з центелою азіатською",
    ) >= 0.64
    assert _score(
        "Renew Propioguard Triple Active Day Cream Денний зволожуючий крем",
        "Крем Renew Propioguard Sunscreen Triple Active Day Cream",
    ) < 0.52
    assert _score(
        "Colorescience Even Up Clinical Pigment Perfector Крем-коректор",
        "Крем для пігментних плям Colorescience Even Up Clinical Pigment Perfector SPF50 30mL",
    ) >= 0.64
    assert _score(
        "Orising Lozione Tonica Deforforante al Lichene d'Islanda Фітоесенціальний лосьйон проти лупи",
        "Фітоесенціальний лосьйон проти випадання волосся Orising H.G. System",
    ) < 0.52
    assert _score(
        "Orising Есенціальна арганова олія для сухого волосся",
        "Органическое аргановое масло для волос Argan Oil Orising, 30 мл",
    ) >= 0.58
    assert _score(
        "Joico Defy Damage Kbond20 Power Masque Маска для пошкодженого волосся",
        "Маска для волосся Joico Defy Damage Protective Masque",
    ) < 0.52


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
    ) < 0.52
    assert _score("Medik8 Crystal Retinal 24", "Medik8 Crystal Retinal 20") < 0.52
    assert _score("Depot No. 101 Shampoo", "Depot No. 100 Shampoo") < 0.52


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
    assert _score(case, "Пристрій для догляду за обличчям Medicube AGE-R Booster Pro X2 (Pink)") < 0.52
    assert _score("Medicube AGE-R Booster Pro", "Чохол Medicube AGE-R Booster Pro Head Case Pink") < 0.52

    mousse = "Orising Фітоесенціальний мінералізуючий мус для волосся 003677"
    assert cp.query_variants(mousse)[0] != "orising"
    assert "мус" in cp.query_variants(mousse)[0] or "003677" in " | ".join(cp.query_variants(mousse))
    assert _score(mousse, "Фітоесенціальний мінералізуючий мус для волосся Orising Mousse") >= 0.64
    assert _score(mousse, "Фітоесенціальний лосьйон проти випадання волосся Orising H.G. System") < 0.52


def test_apostrophe_and_shop_code_do_not_hide_the_same_name():
    lanza = "L'anza Healing Volume Thickening Conditioner кондиціонер для надання об'єму 100452-5949 1000ml"
    assert cp.latin_product_name(lanza).lower().startswith("lanza healing volume")
    assert cp.query_variants(lanza)[0].startswith("lanza healing volume")
    assert not cp.query_variants(lanza)[0].startswith("anza ")
    assert _score(lanza, "Кондиціонер для об'єму L'anza Healing Volume Thickening Conditioner") >= 0.64
    assert _score(lanza, "L'anza Healing ColorCare Conditioner") < 0.52

    orange = "La Sultane De Saba Beurre De Karite Fleur D'oranger Масло каріте з ароматом флердоранжу"
    assert "doranger" in cp.latin_product_name(orange).lower()
    assert _score(orange, "Масло каріте Fleur D'oranger La Sultane De Saba") >= 0.58
    assert _score(orange, "Батер La Sultane De Saba Beurre de Karite Ambre Musc Santal") < 0.52

    bioplasma = (
        "Smart4Derma Bioplasma Smart Elixir Multipeptides Lifting "
        "Інтелектуальна сироватка-еліксир \"Біоплазма\" 109167"
    )
    shop = "Інтелектуальна сироватка-еліксир «БІОПЛАЗМА» Smart4derma серія Ейдж перфоменс код 704"
    assert _score(bioplasma, shop) >= 0.64
    assert _score(
        bioplasma,
        "Порозвужуюча себорегулююча маска «БОСФЕЛІЯ» Smart4derma код 408",
    ) < 0.52
    assert _score(
        "Joico Style and Finish Joiwhip Hold 7 Мус для укладання сильної фіксації",
        "JOICO Лак швидковисихаючий сильної фіксації, фіксація 7-10, 300 ml",
    ) < 0.52
    assert _score(
        "Pelart Laboratory Cleansing Gel For Brightening Гель для обличчя з ефектом освітлення",
        "Очищувальний себорегулюючий гель для жирної шкіри Pelart Laboratory Cleansing Gel For Oily Skin 250m",
        "https://mesobeauty.com.ua/product/cleansing-gel-for-brightening-250/",
    ) < 0.52
    assert _score(
        "Pelart Laboratory Cleansing Gel For Brightening Гель для обличчя з ефектом освітлення",
        "Гель для обличчя з ефектом освітлення Pelart Laboratory Cleansing Gel For Brightening 250 мл",
        "https://makeup.com.ua/ua/product/1136709/",
    ) >= 0.64


def test_encoded_url_and_translit_slug_keep_the_same_name():
    cp.register_brand("Pelart Laboratory")
    cp.register_brand("Smart4derma")
    cp.register_brand("American Crew")
    pelart = "Pelart Laboratory Anti-Pollution Day Cream SPF 20 Денний крем-гель для обличчя з SPF 20"
    pelart_title = "Денний крем-гель «ANTI-POLLUTION» SPF 20 Pelart Laboratory Day Cream 50 мл"
    encoded = (
        "https://mesobeauty.com.ua/product/"
        "%D0%B4%D0%B5%D0%BD%D0%BD%D0%B8%D0%B9-%D0%BA%D1%80%D0%B5%D0%BC-%D0%B3%D0%B5%D0%BB%D1%8C-"
        "anti-pollution-spf-20-pelart-laboratory-day-cream-50-%D0%BC%D0%BB/"
    )
    assert "bb" not in cp.normalize_text(cp.slug_text(encoded)).split()
    assert _score(pelart, pelart_title, encoded) >= 0.64

    bioplasma = (
        "Smart4Derma Bioplasma Smart Elixir Multipeptides Lifting "
        "Інтелектуальна сироватка-еліксир \"Біоплазма\" 109167"
    )
    shop = "Інтелектуальна сироватка-еліксир «БІОПЛАЗМА» Smart4derma серія Ейдж перфоменс код 704"
    assert _score(
        bioplasma,
        shop,
        "https://jokosmet.com.ua/product/intelektualna-syrovatka-eliksyr-bioplazma/",
    ) >= 0.64
    assert _score(
        bioplasma,
        "Порозвужуюча себорегулююча маска «БОСФЕЛІЯ» Smart4derma код 408",
        "https://jokosmet.com.ua/product/porozvuzhuyucha-seboregulyuyucha-maska-bosfeliya/",
    ) < 0.52
    assert _score(
        "American Crew Classic Forming Cream Крем для волосся 50g",
        "Крем для волосся",
        "https://shop.example/american-crew-acumen-firm-hold-grooming-cream/",
    ) < 0.52


def test_shop_spelling_aliases_and_omitted_line_codes_keep_the_same_name():
    cp.register_brand("Curly Shyll")
    cp.register_brand("Pelart Laboratory")
    cp.register_brand("Holy Land")
    cp.register_brand("Styx")
    cp.register_brand("Colorescience")
    cp.register_brand("D'Alba")
    assert _score(
        "Curly Shyll After Salon Care Hair pack Treatment Відновлююча маска для пошкодженого волосся",
        "Curly Shyll – After Salon Care Hairpack Treatment – Відновлююча маска для пошкодженого волосся",
    ) >= 0.64
    assert _score(
        "Pelart Laboratory 3D Moisturizing Cream For Day Use With SPF 30 Денний зволожуючий 3D крем для обличчя",
        "Денний зволожувальний 3D-крем для обличчя, SPF 30 Pelart Laboratory 3D Moisturizing Cream For Day Usu With SPF 30 50 мл",
    ) >= 0.64
    assert _score(
        "Pelart Laboratory 3D Moisturizing Cream For Day Use With SPF 30",
        "Pelart Laboratory 3D Moisturizing Cream For Day Usu With SPF 30",
    ) >= 0.64
    assert _score(
        "Pelart Laboratory R-5 Moisturizing Cream Ceramide Зволожуючий крем від псоріазу із церамідами",
        "Pelart Laboratory Moisturizing Cream Ceramide Зволожувальний крем від псоріазу з церамідами 100 мл",
    ) >= 0.64
    assert _score(
        "Pelart Laboratory R-5 Moisturizing Cream Ceramide Зволожуючий крем від псоріазу із церамідами",
        "Мило від псоріазу з нейтральним pH Pelart Laboratory Soap 250 мл",
    ) < 0.52
    assert _score(
        "Holy Land Cosmetics Alpha-Beta & Retinol Peeling Pads Серветки, що відлущують",
        "Відлущувальні серветки Holy Land ABR Complex Pads 24 шт",
    ) >= 0.64
    assert _score(
        "Holy Land Cosmetics Alpha-Beta & Retinol Day Defense Cream",
        "Відлущувальні серветки Holy Land ABR Complex Pads 24 шт",
    ) < 0.52
    assert _score(
        "Styx Naturcosmetic Aloe Vera Body Scrub Скраб для тіла Алое Вера",
        "Скраб для тіла «Алое Вера» STYX Naturcosmetic Kunst der Korperpflege Aloe Vera Korperpeeling 150 мл",
    ) >= 0.64
    assert _score(
        "D'Alba Waterfull Vegan Sleeping Pack Нічна гелева маска",
        "Зволожувальна нічна маска D'alba Waterfull Sleeping Pack",
    ) >= 0.64
    assert _score(
        "Colorescience Sunforgettable Total Protection Body Shield Сонцезахисний крем для тіла SPF 50",
        "Сонцезахисний крем для тіла Colorescience Body Shield Classic SPF 50",
        "https://beautis.com.ua/ua/colorescience-sunforgettable-body-shield-spf-50/",
    ) >= 0.64
    assert _score(
        "Colorescience Sunforgettable Total Protection Body Shield Сонцезахисний крем для тіла SPF 50",
        "Colorescience Total Protection Body Shield Glow SPF 50",
    ) < 0.52
    assert _score(
        "Colorescience Sunforgettable Total Protection Body Shield Сонцезахисний крем для тіла SPF 50",
        "Colorescience Total Protection No-Show Mineral Body Shield SPF 50",
    ) < 0.52
    assert _score(
        "L'anza Healing Style Air Paste Finishing Hair Spray Паста-спрей для волосся",
        "Повітряна паста Lanza Healing Style Air Paste",
    ) >= 0.64
    assert _score(
        "Styx Naturcosmetic Intimate Wash Lotion Гель для інтимної гігієни",
        "Aroma Derm Styx Naturcosmetic Intim Wasch Lotion - Інтим-гель для душу",
    ) >= 0.58


def test_line_name_color_and_shop_card_id_keep_real_comparisons():
    cp.register_brand("Curaprox")
    cp.register_brand("Academie")
    cp.register_brand("DCL")
    assert _score(
        "Curaprox Black Зубна паста з активованим вугіллям 107563-8856 90ml",
        "Зубна паста з активованим вугіллям Curaprox Black is White, 90 мл",
    ) >= 0.64
    assert _score(
        "Curaprox Be You Yellow Зубна паста зі смаком грейпфрута та бергамота",
        "Зубна паста Curaprox Be You Blue зі смаком ожини",
    ) < 0.52
    assert _score(
        "Academie 12h Radiance Serum Абрикосова сироватка-сяйво 12 годин",
        "Academie 12h Radiance Serum Абрикосова сироватка-сяйво",
        "https://krasota.shop/ua/brendy/academie/academie-12h-radiance-serum-abrikosovaya-syvorotka-siyanie-7.html",
    ) >= 0.64
    assert _score(
        "Academie 12h Radiance Serum Абрикосова сироватка-сяйво 12 годин",
        "Абрикосова Сироватка Сяйво 8 годин Academie Radiance Serum 8h",
    ) < 0.52
    assert _score(
        "DCL G10 Radiance Peel Домашній пілінг із гліколевою кислотою 10%",
        "Пілінг Педи DCL G10 Radiance Peel 50 pads",
    ) >= 0.64
    assert _score("Medik8 Crystal Retinal 24", "Medik8 Crystal Retinal 20") < 0.52
    assert _score(
        "Curaprox Be You Yellow Зубна паста зі смаком грейпфрута та бергамота",
        "Зубна паста освітлююча Грейпфрут і Бергамот Curaprox Be You 60 мл",
    ) >= 0.64
    assert _score(
        "Curaprox Be You Yellow Зубна паста зі смаком грейпфрута та бергамота",
        "Зубна паста зі смаком грейпфрута і бергамота Curaprox Be You Rising Star Toothpaste 60 мл",
    ) >= 0.64
    assert _score(
        "Curaprox Be You Yellow Зубна паста зі смаком грейпфрута та бергамота",
        "Відбілююча зубна паста Curaprox BE YOU ДЖИН ТА ТОНІК",
    ) < 0.52
    assert _score(
        "iS Clinical Eclipse PerfecTint Beige SPF50+ Крем сонцезахисний бежевий",
        "IS Clinical Eclipse SPF 50+ Perfec Tint Beige 100g Сонцезахисний крем бежевий",
    ) >= 0.64
    assert _score(
        "iS Clinical Extreme Protect SPF 40 Perfec Tint Крем сонцезахисний з тоном Beige",
        "Сонцезахисний крем iS Clinical Extreme Protect SPF 40 PerfecTint Beige 100 g",
    ) >= 0.64
    assert _score(
        "Atache C Vital Multivitamin A+C Мультивітамінний крем для очей",
        "Atache C Vital Multi Vitamin A + C Eye Contour Cream",
    ) >= 0.64
    assert _score(
        "Abril et Nature Bain Shampoo Keratin Шампунь із кератином 250ml",
        "Відновлюючий шампунь з кератином Abril et NatureBain Shampoo Keratin 250 мл",
    ) >= 0.64
    assert _score(
        "Academie BAUME ACTIF HYDRATANT MATIFIANT Активний зволожуючий матуючий бальзам",
        "Матуючий зволожуючий бальзам / Baume Hydratant Matifiant Academie Mattifying Moisture Balm",
    ) >= 0.64
    assert _score(
        "Academie Derm Acte Lotion Peeling Eclat Лосьйон-пілінг",
        "Academie Derm Acte Radiance Exfoliating Lotion Лосьйон-пілінг для сяйва шкіри",
    ) >= 0.64
    assert _score(
        "Academie Masque eclat Маска-сяйво бургунська чорна смородина",
        "Абрикосова маска Academie Radiance Apricot Mask",
    ) < 0.52
    assert _score(
        "Academie Pure Hydrating Matifying Fluid Зволожуючий матуючий флюїд",
        "Academie Derm Acte Pore Minimizing Mattifying Fluid",
    ) < 0.52
    assert _score(
        "L'anza Healing Moisture Kukui Conditioner Зволожуючий кондиціонер",
        "L'anza Healing Volume Kukui Conditioner",
    ) < 0.52
    assert _score(
        "Abril et Nature Repair Molecular Therapy Shampoo Шампунь молекулярне відновлення",
        "Шампунь молекулярне відновлення Abril et Natu...",
    ) >= 0.64
    assert _score(
        "Abril et Nature Repair Molecular Therapy Shampoo Шампунь молекулярне відновлення",
        "Маска молекулярне відновлення Abril et Natu...",
    ) < 0.52
    assert _score(
        "Academie Fluide hidratant haute protection FPS 30 PA+++ UVA UVB Зволожуюча захисна емульсія SPF 30",
        "Зволожувальна захисна емульсія SPF 30 / Academie Fluide Hydratant Haute Protection SPF 30, 40мл",
    ) >= 0.64
    assert _score(
        "Academie Fluide hidratant haute protection FPS 30 Зволожуюча захисна емульсія SPF 30",
        "Academie Fluide Solaire Visage SPF 50+ Сонцезахисний флюїд",
    ) < 0.52
    assert _score(
        "iS Clinical Pure Calm Collection Набір догляд за чутливою шкірою",
        "Is Clinical Pure Calm Collection - Догляд за чутливою шкірою",
    ) >= 0.64
    assert _score(
        "Academie Regenerating Treatment Foundation Регенеруюча тональна основа",
        "Academie Regenerating Treatment Foundation",
    ) >= 0.64
    assert _score(
        "Theramid Teramyde UltrHA Зволожувальна сироватка з гліцерином і гіалуроновою кислотою",
        "Theramid UltrHA - Зволожувальна сироватка з гліцерином і гіалуроновою кислотою",
    ) >= 0.64
    assert _score(
        "Theramid Travel-size Discovery Set Набір мініатюр",
        "Набір мініатюр Theramid Discovery Kit",
    ) >= 0.64
    assert _score(
        "Atache Soft Derm Healing Mask Заспокійлива маска антистрес",
        "Atache Soft Derm 50ml Заспокійлива антистрес маска для обличчя",
        "https://vbeauty.com.ua/atache-soft-derm-50ml-zaspokiilyva-antystres-maska-dlia-oblychchia.html",
    ) >= 0.64
    assert _score(
        "American Crew Classic Forming Cream Крем для волосся 50g",
        "Крем для волосся",
        "https://shop.example/american-crew-acumen-firm-hold-grooming-cream/",
    ) < 0.52


def test_shop_renames_and_omitted_set_words_keep_the_same_sku():
    cp.register_brand("Academie")
    cp.register_brand("Abril et Nature")
    cp.register_brand("Demax")
    cp.register_brand("Innoaesthetics")
    cp.register_brand("iS Clinical")
    assert _score(
        "Academie Fluide hidratant haute protection FPS 30 PA+++ UVA UVB Зволожуюча захисна емульсія SPF 30",
        "Зволожуюча захисна емульсія SPF 30 Academie Derm Acte High Protection Moisturizing Fluid",
    ) >= 0.64
    assert _score(
        "Academie Fluide hidratant haute protection FPS 30 Зволожуюча захисна емульсія SPF 30",
        "Academie Fluide Solaire Visage SPF 50+ Сонцезахисний флюїд",
    ) < 0.52
    assert _score(
        "Abril et Nature Fepean 2000 Prevention +Plus Fortifying Hair Lotion Лосьйон від випадання волосся",
        "Лосьйон проти випадіння волосся Abril et Nature Fepean 2000 Anti-hair Loss Prevention Plus Lotion Accelerating Hair Growth",
    ) >= 0.64
    assert _score(
        "Abril et Nature Fepean 2000 Prevention +Plus Fortifying Hair Lotion Лосьйон від випадання волосся",
        "Abril et Nature Vitamin Lotion Лосьйон від випадіння волосся",
    ) < 0.52
    assert _score(
        "Abril et Nature Fepean 2000 Prevention +Plus Fortifying Hair Lotion Лосьйон від випадання волосся",
        "Шампунь проти випадіння Abril et Nature Fepean 2000 Anti-Hair Loss Shampoo",
    ) < 0.52
    assert _score(
        "Abril et Nature Stem Cells Bain Serum Essential Light Сироватка для тонкого та ламкого волосся",
        "Сироватка для тонкого та ламкого волосся Abril et Nature Regenerating Serum Essential Light For Fine Hair Ends",
    ) >= 0.64
    assert _score(
        "Abril et Nature Stem Cells Bain Serum Essential Light Сироватка для тонкого та ламкого волосся",
        "Маска для тонкого та ламкого волосся Abril et Nature Stem Cells Instant Mask Essential Light",
    ) < 0.52
    assert _score(
        "Demax Protect Cover Protect SPF 50 Matt Sunblock Захисний матуючий санблок SPF 50",
        "Sun protect SPF 50 matt sunblock - Захисний матуючий санблок, SPF 50, Demax",
        "https://estetshop.com.ua/katalog/krem-dlya-litsa/zashchitnyj-matiruyushchij-sanblok-spf-50-cover-protect-spf-50/",
    ) >= 0.64
    assert _score(
        "Demax Protect Cover Protect SPF 50 Matt Sunblock Захисний матуючий санблок SPF 50",
        "Demax Sun Protect Two-In-One Захисний санблок SPF 50",
    ) < 0.52
    assert _score(
        "Demax Placental Activating Mask Плацентарна маска-активатор «Вітамін С та цераміди»",
        "Anti-age placental perfect mask vitamin C + ceramides Плацентарна маска-активатор \"Вітамін С та цераміди\" Demax",
    ) >= 0.64
    assert _score(
        "Demax Placental Cream Плацентарний крем",
        "Anti-age placental perfect mask vitamin C + ceramides Плацентарна маска-активатор",
    ) < 0.52
    assert _score(
        "Innoaesthetics Age Rescue 24H Cream Активний антивіковий крем для обличчя",
        "Активний антивіковий крем INNOAESTHETICS INNO-DERMA Age Rescue 50 мл",
    ) >= 0.64
    assert _score(
        "Innoaesthetics Age Rescue 24H Cream Активний антивіковий крем для обличчя",
        "Innoaesthetics Dark Spot Eraser 24H Cream Активний освітлюючий крем для обличчя",
    ) < 0.52
    assert _score(
        "Academie 12h Radiance Serum Абрикосова сироватка-сяйво 12 годин",
        "Абрикосова Сироватка Сяйво 8 годин Academie Radiance Serum 8h",
    ) < 0.52
    assert _score(
        "iS Clinical Warm Up Cool Down Clinical Facial Набір медовий спа-догляд",
        "Медовий спа-догляд Is Clinical Warm Up Cool Down",
    ) >= 0.64
    assert _score(
        "iS Clinical Warm Up Cool Down Clinical Facial Набір медовий спа-догляд",
        "iS Clinical Smooth & Soothe Clinical Facial Набір спа-догляд оксамитова шкіра",
    ) < 0.52
    assert _score(
        "Academie DermActe ultimate line correction serum Коректуюча сироватка від зморшок",
        "Коригувальна сироватка від зморшок",
        "https://luxmarafet.com/ua/academie-derm-acte-ultimate-line-correcting-serum/",
    ) >= 0.64
    assert _score(
        "Abril Et Nature Shine Finish Molecular Oil Spray Блиск для волосся",
        "Спрей для блиску волосся з гіалуроновою кислотою Abril et Nature Final Touch Spray For Hair Shine",
    ) < 0.52
    assert _score(
        "iS Clinical Eclipse PerfecTint Beige SPF50+ Крем сонцезахисний бежевий",
        "Сонцезахисний Крем Бежевий iS Clinical Extreme Protect PerfecTint Beige SPF 50",
    ) < 0.52
    assert _score(
        "Demax Age Control Absolute Lift Serum Face & Neck Ліфтинг-сироватка для обличчя та шиї",
        "Ліфтинг-сироватка для обличчя та шиї Demax Age Control Absolute Wrinkles Control Face & Neck Serum 15 мл",
    ) >= 0.64
    assert _score(
        "Demax Age Control Absolute Lift Serum Face & Neck Ліфтинг-сироватка для обличчя та шиї",
        "Demax Age Control Absolute Eye Serum Matrix Booster Модулююча сироватка для контуру очей",
    ) < 0.52
    assert _score(
        "Demax Age Control Ultra Night Cream Peptide Filler Нічний заповнюючий ліфтинг-крем з пептидами",
        "Demax Age Control Ultra-Lifting Night Cream Peptide Peptide - Нічний заповнюючий ліфтинг-крем з пептидами",
    ) >= 0.64
    assert _score(
        "Curaprox Be You Green Зубна паста зі смаком яблука та алое",
        "Відбілююча зубна паста Curaprox BE YOU ДЖИН ТА ТОНІК",
        "https://www.beauty-systema.com/shop/be-you-gin-tonik/",
    ) < 0.52
    assert _score(
        "Curaprox Be You Green Зубна паста зі смаком яблука та алое",
        "Зубна паста відбілююча",
        "https://beaut.ua/product/body-care/zubna-pasta-vidbilyuyucha-be-you-curaprox-60ml/",
    ) < 0.52
    assert _score(
        "Cuskin Clean-Up Skinfit Cushionpact No.19 SPF 50+ PA+++ Інноваційний кушон зі змінним блоком (19 тон)",
        "CU Skin Clean-Up Skinfit Cushion Pact Інноваційний кушон зі змінним блоком SPF50+ PA+++",
    ) < 0.64
    assert _score(
        "Image Skincare I Enhance 25% Kojic Acid Facial Enhancer Концентрат для обличчя",
        "Концентрат Койєва кислота Image Skincare I Enhance Kojic Acid Facial Enhancer",
    ) < 0.64
    assert _score(
        "Instytutum Longevity Tone and Collagen Set Протокол Longevity тонус і колаген",
        "Instytutum Longevity Firmness and Collagen Set - Протокол тонус і колаген",
    ) < 0.52
    assert _score(
        "Bali Body Tinted Super Serum Tan SPF30 Тональна основа для обличчя",
        "Bali Body Tinted Super Serum SPF30 Natural Тональна основа для обличчя SPF30 30ml",
    ) < 0.52
    assert _score(
        "Histolab Fade Out Histo K Cream Крем післяпроцедурний з вітаміном К",
        "Histolab Red Out Histo K Cream",
        "https://dermal-cosmetics.com.ua/product/histolab-fade-out-histo-k-cream/",
    ) < 0.52
    assert _score(
        "Academie Lait pour le Corps au Collagene Marin Молочко для тіла з морським колагеном",
        "Молочко для тіла з морським колагеном Academie Body Lotion With Collagen From The Sea",
    ) >= 0.64
    assert _score(
        "Academie Masque multi-vitamine provitamine B5 & vitamines E,C,PP Мультивітамінна маска",
        "Мультивітамінна маска Academie Derm Acte Multivitamin Mask",
        "https://kosmetolog.ua/ua/products/101973-multivitaminnaya-maska-academie-derm-acte-masque-multi-vitamine-50-ml",
    ) >= 0.64
    assert _score(
        "оксамит - Academie Creme Veloutee М'який зволожуючий крем",
        "Оксамитовий зволожувальний крем Academie Hydraderm Velvety Cream",
    ) >= 0.64
    assert _score(
        "оксамит - Academie Creme Veloutee М'який зволожуючий крем",
        "Зволожувальний крем Academie Youth Repair Moisturizing And Regenerating Care",
        "https://laserhousecosmetics.com.ua/ua/1444-uvlazhnyaushchiy-krem-academie-visage-soin-hydratant-50-ml/",
    ) < 0.52
    assert _score(
        "Academie Clean Micellar Cleansing Water Міцелярна вода для вмивання",
        "Міцелярна вода Academie Derm Acte Micellar Cleansing Water",
        "https://kosmetolog.ua/ua/products/101963-mitsellyarnaya-voda-academie-derm-acte-eau-demaquillante-micellaire-2",
    ) < 0.52
    assert _score(
        "Academie Lotion Tonique Eclaircissante Освітлюючий тонік",
        "Освітлювальний тонік Academie White Derm Acte Brightening Toner",
        "https://kosmetolog.ua/ua/products/101978-osvetlyaushchiy-tonik-academie-white-derm-acte-lotion-tonique-eclairc",
    ) >= 0.64
    assert _score(
        "Raywell BIO Liss Smoothing Cream Крем-стайлер для випрямлення волосся",
        "Крем-стайлер RAYWELL B.IO LISS для розгладження волосся 200 мл",
    ) >= 0.64
    assert _score(
        "Holy Land Cosmetics Alpha-Beta & Retinol Day Defense Cream Денний захисний крем",
        "Holy Land Abr Complex Defense Cream Денний захисний крем для жирної, комбінованої і нормальної шкіри",
    ) >= 0.64
    assert _score(
        "Holy Land Cosmetics Alpha-Beta & Retinol Day Defense Cream Денний захисний крем",
        "Holy Land крем денний ALPHA COMPLEX DAY DEFENSE CREAM",
    ) < 0.52
    assert _score(
        "Dr. Spiller Wash Cream Крем для вмивання для гіперчутливої шкіри",
        "Dr. Spiller Liquid Wash",
    ) < 0.52
    assert _score(
        "RejudiCare Synergy Pore Solution Відлущуючий тонік для жирної та проблемної шкіри",
        "Rejudicare Pore Solution Відлущуючий тонік для жирної шкіри",
    ) >= 0.64
    assert _score(
        "Cuskin Dr. Solution EGF Exosome Ampoule Ревіталізуюча ампула з екзосомами та EGF",
        "Ревіталізувальна ампула з екзосомами та EGF Dr. Solution Cuskin, 38 мл",
    ) >= 0.64
    assert _score(
        "Circadia Emergency Eye Lift Сироватка експрес-ліфтинг для шкіри навколо очей",
        "Circadia Eye Lift Serum Сироватка експрес-ліфтинг для шкіри навколо очей",
        "https://krasota.shop/ua/brendy/circadia/circadia-eye-lift-serum-s-rovatka-jeksprjes-lift-ng-dlja-shkir-navkolo-ochjej.html",
    ) >= 0.64
    assert _score(
        "Dr. Kadir Hemp Essential Oil Serum For Dry Skin Олія-сироватка з екстрактом канабісу для сухої шкіри",
        "Олія-сироватка для сухої шкіри з екстрактом коноплі Dr. Kadir Hemp Oil Serum For Dry Skin 2x10 мл",
        "https://kosmetolog.ua/ua/products/109294-maslo-syvorotka-dlia-sukhoi-kozhy-s-ekstraktom-konoply-dr.-kadir-hemp-oil-serum-for-dry-s",
    ) >= 0.64
    assert _score(
        "Moroccanoil High Shine Gloss Mask Маска для блиску волосся",
        "MOROCCANOIL Маска для блиску волосся, 75 ml",
        "https://drbeauty.com.ua/ua/moroccanoil-maska-dlja-bleska-volos--75-ml/",
    ) >= 0.64
    assert _score(
        "Mediceuticals Scalpro Mini Ідеальна міні щітка для шкіри голови та волосся",
        "Mediceuticals - Ідеальна міні щітка для шкіри голови та волосся",
        "https://dermal-cosmetics.com.ua/product/mediceuticals-idealna-mini-shhitka-dlya-shkiry-golovy-ta-volossya/",
    ) >= 0.64
    assert _score(
        "American Crew Classic Forming Cream Крем для волосся",
        "Крем для волосся",
        "https://shop.example/american-crew-acumen-firm-hold-grooming-cream/",
    ) < 0.52
    assert _score(
        "Christina Line Repair Nutrient Berries Beauty Mask Зволожуюча маска з ягодами для обличчя",
        "Зволожуюча маска для обличчя",
        "https://luxmarafet.com/ua/christina-line-repair-hydra-orchid-hydration-mask/",
    ) < 0.52
    assert _score(
        "Dr. Spiller Thymovit E Repair Mask Очищаюча маска для проблемної шкіри",
        "Dr. Spiller Thymovit E Repair Mask",
    ) >= 0.64
    assert _score(
        "Histolab Premium Energizing Solution Омолоджуюча пре-сироватка тонер з пептидним комплексом",
        "Histolab Premium Energizing Solution - Тонік омолоджуючий з пептидним комплексом",
    ) >= 0.64
    assert _score(
        "Curaprox CHX 205 Balance Perio Plus+ Ополіскувач для ротової порожнини",
        "Curaprox Oral Rinse Perio Plus Balance CHX 0.05 - Ополіскувач для ротової порожнини",
    ) >= 0.64
    assert _score(
        "Curaprox CHX 205 Balance Perio Plus+ Ополіскувач для ротової порожнини",
        "Curaprox Oral Rinse Perio Plus Forte CHX 0.20 - Ополіскувач для ротової порожнини",
    ) < 0.52
    assert _score(
        "Curaprox CS Smart Зубна щітка (4-12 років) Синя",
        "Дитяча зубна щітка від 5 років Синя Curaprox CS Smart, d 0.08 мм",
    ) >= 0.64
    assert _score(
        "Curaprox CS Smart Зубна щітка (4-12 років) Синя",
        "Дитяча зубна щітка від 5 років Curaprox CS Smart, d 0.08 мм помаранчево-рожева",
    ) < 0.52
    assert _score(
        "Curaprox CS Smart Зубна щітка (4-12 років) Жовта з синьою щетиною",
        "Дитяча зубна щітка від 5 років Синя Curaprox CS Smart, d 0.08 мм",
    ) < 0.52
    assert _score(
        "Moroccanoil Restorative Hair Mask Відновлююча маска",
        "Moroccanoil Інтенсивно зволожуюча маска для волос, 75 ml",
        "https://drbeauty.com.ua/ua/moroccanoil-intensivno-uvlazhnyayushchaya-maska-dlya-volos-nf-00009009/",
    ) < 0.52
    assert _score(
        "La Sultane de Saba Corporal Balm Rose Бальзам для тіла Rose",
        "Бальзам для тіла Аюрведичний La Sultane de Saba",
        "https://angel-beauty.com.ua/ua/balyzam-dlya-t-la-ayurv-dichniy-la-sultane-de-saba.html",
    ) < 0.52
    assert _score(
        "Histomer Natural Bronze Golden Tan Крем-активатор засмаги для обличчя та тіла",
        "Histomer Natural Bronze Golden Tan - Крем-активатор засмаги для обличчя та тіла",
    ) >= 0.64
    assert _score(
        "Bali Body Tinted Super Serum Tan SPF30 Тональна основа для обличчя",
        "Bali Body Tinted Super Serum SPF30 Natural Тональна основа для обличчя SPF30 30ml",
    ) < 0.52
    assert _score(
        "Elemis Pro-Collagen Cleansing Balm Бальзам для вмивання Про-Коллаген 100ml",
        "Бальзам для Умивання Про-Колаген Elemis Pro-Collagen Cleansing Balm",
        "https://profcare.com.ua/dlya-lica/balzam-dlya-umyvaniya-elemis-pro-collagen-cleansing-balm-105-gr",
    ) >= 0.64
    assert _score(
        "Elemis Pro-Collagen Cleansing Balm Бальзам для вмивання Про-Коллаген 100ml",
        "Бальзам для Вмивання без Аромату Elemis Pro-Collagen Naked Cleansing Balm (100 гр)",
    ) < 0.52
    assert _score(
        "Medik8 Firm Favourites Kit Набір для зволоження",
        "Medik8 Firm Favourites - Набір для ліфтингу",
    ) < 0.52
    assert _score(
        "Acnemy Zitminis Набір міні-засобів для догляду за проблемною шкірою обличчя",
        "Набір проти акне Acnemy Zitminis",
    ) >= 0.64
    assert _score(
        "Acnemy Zitback Спрей для тіла з акне",
        "Acnemy Zitback Spray Blemish Clarifying Body Spray - Спрей для тіла з акне",
    ) >= 0.64
    assert _score(
        "VT Cosmetics Cica Daily Soothing Mask Набір щоденних заспокійливих тканинних масок з азіатською центелою",
        "Заспокійлива тканинна маска з азіатською центелою VT Cosmetics Cica Daily Soothing Mask 30 шт",
    ) >= 0.64
    assert _score(
        "Biodance Bio-Collagen Real Deep Mask Набір колагенових гідрогелевих масок",
        "Колагенова гідрогелева маска Biodance Bio-Collagen Real Deep Mask",
    ) < 0.52
    assert _score(
        "Envie Luxury Chromactive Color Protector Mask Маска для збереження кольору з екстрактом гранату",
        "Маска для збереження кольору з екстрактом граната Envie Luxury Chromaсtive Color Protector Mask",
    ) >= 0.64
    assert _score(
        "Keune 1922 by J.M Refreshing Shampoo Освіжаючий шампунь",
        "Шампунь Освіжаючий KEUNE Refreshing Shampoo 250ml",
        "https://shop.example/keune-refreshing-shampoo-9568/",
    ) >= 0.64
    assert _score(
        "Keune 1922 by J.M Refreshing Shampoo Освіжаючий шампунь",
        "Keune 1922 BY J.M. Fortifying Shampoo Distilled Шампунь для чоловіків Зміцнюючий",
    ) < 0.52
    assert _score(
        "iS Clinical Eclipse SPF 50+ Крем сонцезахисний",
        "IS Clinical Eclipse SPF 50+ Perfec Tint Beige 100g Сонцезахисний крем бежевий",
    ) < 0.52


def test_normal_shop_deviations_still_match_the_same_sku():
    cp.register_brand("Braderm")
    cp.register_brand("RejudiCare")
    assert cp.normalize_text("канабісу коноплі олія") == cp.normalize_text("канабису конопли олия")
    assert _score(
        "Bali Body Watermelon Tanning Oil SPF50 Кавунова олія для засмаги",
        "Bali Body – Watermelon Tanning Oil SPF 6/15/50 – Олія для посилення засмаги",
    ) >= 0.52
    assert _score(
        "Bali Body Watermelon Tanning Oil SPF50 Кавунова олія для засмаги",
        "Масло для засмаги Bali Body Watermelon Tanning Oil SPF6",
    ) < 0.52
    assert _score(
        "Braderm Axatopic Detergente Gel Гель для очищення ніжної та сухої шкіри",
        "Braderm Axatopic Gel Делікатний гель для очищення шкіри",
    ) >= 0.52
    assert _score(
        "Dr. Kadir Aqua-Cactus Moisturizer Cream Зволожуючий крем з Кактусом",
        "Зволожуюча емульсія Dr. Kadir Aqua Cactus Moisturizer",
    ) >= 0.52
    assert _score(
        "RejudiCare Synergy Pore Solution Відлущуючий тонік для жирної та проблемної шкіри",
        "Відлущуючий тонік для обличчя RejudiCare Pore Solution",
    ) >= 0.52
    assert _score(
        "iS Clinical Youth Eye Complex Крем для догляду навколо очей",
        "Омолоджуючий крем для обличчя Is Clinical Youth Complex, 30 г",
    ) < 0.52
    assert _score(
        "Biodance Bio-Collagen Real Deep Mask Набір колагенових гідрогелевих масок",
        "Колагенова гідрогелева маска Biodance Bio-Collagen Real Deep Mask",
    ) < 0.52


def test_thalgo_shop_renames_and_shower_oil_match_the_same_sku():
    assert _score(
        "Thalgo Islands Shower Oil Шовковиста гель-олія для душу 107840",
        "Thalgo Spa Relaxing Shower Oil",
    ) >= 0.52
    assert _score(
        "Thalgo Islands Shower Oil Шовковиста гель-олія для душу 107840",
        "Олія для душу Thalgo Islands Shower Oil 150 мл",
    ) >= 0.52
    assert _score(
        "Thalgo Islands Shower Oil Шовковиста гель-олія для душу 107840",
        "Thalgo Marine Shower Gel",
    ) < 0.52
    assert _score(
        "Thalgo Smooth Island Cream Розкішний крем 107841",
        "Розкішний крем для тіла Острови Thalgo Islands Luscious Cream 200 мл",
    ) >= 0.52
    assert _score(
        "Thalgo Smooth Island Cream Розкішний крем 107841",
        "Шовковий крем Thalgo Indoceane Silky Smooth Cream",
    ) < 0.52
    assert _score(
        "Thalgo Masque Anti-Soif Зволожуюча маска 101116-6201 1шт",
        "Thalgo Thirst Quenching Shot Mask 20 мл",
    ) >= 0.52
    assert _score(
        "Thalgo Masque Anti-Soif Зволожуюча маска 101116-6201 1шт",
        "Thalgo Energy Booster Shot Mask",
    ) < 0.52
    assert _score(
        "Thalgo Masque Shot Booster dEnergie Маска проти втоми 101117-6206 5шт",
        "Thalgo Energy Booster Shot Mask 20 мл",
    ) < 0.52
    assert _score(
        "Thalgo Micro-Exploded Marine Algae Мікронізовані морські водорості 107843",
        "Мікронізовані морські водорості Thalgo Micronized Marine Algae",
    ) >= 0.52
    assert _score(
        "Thalgo Micro-Exploded Marine Algae Мікронізовані морські водорості 107843",
        "Мило Thalgo Micronized Marine Algae Cleansing Bar",
    ) < 0.52
    assert _score(
        "Thalgo Hydration Beauty Set Набір Відкриття зволоження 112976",
        "Thalgo Hydration Beauty Kit",
    ) >= 0.52
    assert _score(
        "Thalgo Hydration Beauty Set Набір Відкриття зволоження 112976",
        "Thalgo Hydrating Ritual Kit",
    ) < 0.52
    assert _score(
        "Thalgo Post-Peeling Marin Repairing Balm Заспокійливий відновлюючий бальзам 105149",
        "Заспокійливий відновлюючий бальзам THALGO SOOTHING REPAIRING BALM",
    ) >= 0.52
    assert _score(
        "Thalgo Post-Peeling Marin Repairing Balm Заспокійливий відновлюючий бальзам 105149",
        "Thalgo Post-Peeling Marin Sunscreen SPF 50",
    ) < 0.52
    assert "thalgo islands luscious cream" in cp.query_variants(
        "Thalgo Smooth Island Cream Розкішний крем 107841"
    )
    assert "thalgo thirst quenching" in cp.query_variants(
        "Thalgo Masque Anti-Soif Зволожуюча маска 101116-6201 1шт"
    )

