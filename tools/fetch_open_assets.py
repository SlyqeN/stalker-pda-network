"""
Загрузка подлинных графических ресурсов S.T.A.L.K.E.R. из открытых источников
(S.T.A.L.K.E.R. Wiki / Fandom и открытый репозиторий thexii/stalker-map).

Скрипт скачивает:
- оригинальную карту Зоны (SoC PDA Global Map, без искажений и водяных знаков);
- внутриигровые портреты персонажей для группировок (123x87 / 165x108);
- официальные нашивки группировок (прозрачный PNG RGBA);
- значки тактических меток КПК (аномалии, артефакты, тайники, опасность, лагерь);
- иконку окна КПК и подлинную фотографию из Зоны для демонстрации передачи файлов.
"""

from __future__ import annotations

import io
import urllib.request
import zipfile
from pathlib import Path

from PIL import Image

BASE_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = BASE_DIR / "assets"
FONTS_DIR = ASSETS_DIR / "fonts"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "https://stalker.fandom.com/",
    "Accept": "image/*,*/*;q=0.8",
}

ASSETS_TO_FETCH: dict[str, str] = {
    # Оригинальная карта Зоны из S.T.A.L.K.E.R.: Тень Чернобыля (1024x2048)
    "_raw_zone_map.jpg": (
        "https://static.wikia.nocookie.net/stalker/images/e/e4/"
        "Zone_Map.jpg/revision/latest?cb=20120906004500"
    ),
    # Портреты персонажей (игровые иконки ЗП / ТЧ)
    "avatar_loner.png": (
        "https://static.wikia.nocookie.net/stalker/images/8/8d/"
        "CoP-Strelok-Portrait.png/revision/latest?cb=20200201085006"
    ),
    "avatar_duty.png": (
        "https://static.wikia.nocookie.net/stalker/images/e/e7/"
        "Icon_SoC_character_stalker_do_komandir.png/revision/latest?cb=20230801152625"
    ),
    "avatar_freedom.png": (
        "https://static.wikia.nocookie.net/stalker/images/b/b2/"
        "Icon_SoC_character_stalker_sv_leader.png/revision/latest?cb=20230805112702"
    ),
    "avatar_ecolog.png": (
        "https://static.wikia.nocookie.net/stalker/images/8/8f/"
        "Icon_CoP_character_Sokolov_ecolog.png/revision/latest?cb=20230807151054"
    ),
    "avatar_merc.png": (
        "https://static.wikia.nocookie.net/stalker/images/7/73/"
        "CoP_portrait_Merc_4.png/revision/latest?cb=20230802180935"
    ),
    # Именные портреты ключевых персонажей (ТЧ / ЗП, 165x108)
    "avatar_sidorovich.png": (
        "https://static.wikia.nocookie.net/stalker/images/2/2f/"
        "SoC_portrait_Sidorovich.png/revision/latest?cb=20230811203624"
    ),
    "avatar_barkeep.png": (
        "https://static.wikia.nocookie.net/stalker/images/0/0a/"
        "SoC_portrait_Barkeep.png/revision/latest?cb=20240222102604"
    ),
    "avatar_sakharov.png": (
        "https://static.wikia.nocookie.net/stalker/images/2/22/"
        "Icon_SoC_character_ucheniy_2.png/revision/latest?cb=20210626112025&path-prefix=ru"
    ),
    "avatar_nimble.png": (
        "https://static.wikia.nocookie.net/stalker/images/6/6f/"
        "SoC_portrait_Nimble.png/revision/latest?cb=20230807165332"
    ),
    "avatar_wolf.png": (
        "https://static.wikia.nocookie.net/stalker/images/5/58/"
        "SoC_portrait_Wolf.png/revision/latest?cb=20230811195206"
    ),
    "avatar_petruha.png": (
        "https://static.wikia.nocookie.net/stalker/images/f/f7/"
        "SoC_portrait_Petruha.png/revision/latest?cb=20230801184416"
    ),
    "avatar_loner_alt1.png": (
        "https://static.wikia.nocookie.net/stalker/images/0/0e/"
        "Icon_SoC_character_stalker_neytral_balon_1.png/revision/latest?cb=20230812121750"
    ),
    "avatar_loner_alt2.png": (
        "https://static.wikia.nocookie.net/stalker/images/7/7e/"
        "Icon_SoC_character_green_stalker_1.png/revision/latest?cb=20230812121749"
    ),
    "avatar_duty_alt.png": (
        "https://static.wikia.nocookie.net/stalker/images/4/46/"
        "Icon_SoC_character_stalker_do_balon_1.png/revision/latest?cb=20230801152627"
    ),
    # Нашивки группировок (прозрачный PNG RGBA)
    "patch_loner.png": (
        "https://static.wikia.nocookie.net/stalker/images/0/0a/"
        "S2_patch_clean_loners.png/revision/latest?cb=20250117074425"
    ),
    "patch_duty.png": (
        "https://static.wikia.nocookie.net/stalker/images/f/fa/"
        "S2_patch_clean_duty.png/revision/latest?cb=20250117074712"
    ),
    "patch_freedom.png": (
        "https://static.wikia.nocookie.net/stalker/images/2/26/"
        "S2_patch_clean_freedom.png/revision/latest?cb=20250117081810"
    ),
    "patch_ecolog.png": (
        "https://static.wikia.nocookie.net/stalker/images/f/f3/"
        "S2_patch_clean_scientists.png/revision/latest?cb=20250117074841"
    ),
    "patch_merc.png": (
        "https://static.wikia.nocookie.net/stalker/images/b/bc/"
        "S2_patch_clean_corps.png/revision/latest?cb=20250117074549"
    ),
    # Значок КПК для иконки окна
    "pda_icon.png": (
        "https://static.wikia.nocookie.net/stalker/images/6/6a/"
        "Cs_icon_pda.png/revision/latest?cb=20111229132428"
    ),
    # Маркеры тактической карты (репозиторий thexii/stalker-map)
    "marker_anomaly.png": (
        "https://raw.githubusercontent.com/thexii/stalker-map/master/"
        "src/assets/images/s2/Markers/Texture_Anomaly_NotActive_General_Shadow.png"
    ),
    "marker_artifact.png": (
        "https://raw.githubusercontent.com/thexii/stalker-map/master/"
        "src/assets/images/s2/Markers/Texture_Archianomaly_NotActive_General_Shadow.png"
    ),
    "marker_stash.png": (
        "https://raw.githubusercontent.com/thexii/stalker-map/master/"
        "src/assets/images/s2/Markers/Texture_Storage_NotActive_General_Shadow.png"
    ),
    "marker_sos.png": (
        "https://raw.githubusercontent.com/thexii/stalker-map/master/"
        "src/assets/images/s2/Markers/Texture_Dangerous_NotActive_General_Shadow.png"
    ),
    "marker_camp.png": (
        "https://raw.githubusercontent.com/thexii/stalker-map/master/"
        "src/assets/images/s2/Markers/Texture_Camp_NotActive_General_Shadow.png"
    ),
    # Подлинное изображение Зоны для демонстрации передачи бинарных файлов
    "intel_zone_photo.jpg": (
        "https://static.wikia.nocookie.net/stalker/images/6/69/"
        "The_Zone_1.jpg/revision/latest?cb=20090729080851"
    ),
    # Иконки флешек и документов (инвентарь ТЧ / ЧН)
    "icon_flash_black.png": (
        "https://static.wikia.nocookie.net/stalker/images/7/7a/"
        "Cs_icon_flash_drive_black.png/revision/latest?cb=20111106232021"
    ),
    "icon_flash_blue.png": (
        "https://static.wikia.nocookie.net/stalker/images/d/d8/"
        "Cs_icon_flash_drive_blue.png/revision/latest?cb=20111106231934"
    ),
    "icon_docs_case.png": (
        "https://static.wikia.nocookie.net/stalker/images/b/ba/"
        "Documents_case_SoC_icon.png/revision/latest?cb=20230625102410"
    ),
    "icon_docs_x16.png": (
        "https://static.wikia.nocookie.net/stalker/images/f/fb/"
        "X16_documents_icon.png/revision/latest?cb=20230625100743"
    ),
}

FONTS_TO_FETCH: dict[str, str] = {
    "PTSansNarrow-Regular.ttf": (
        "https://github.com/google/fonts/raw/main/ofl/ptsansnarrow/"
        "PT_Sans-Narrow-Web-Regular.ttf"
    ),
    "PTSansNarrow-Bold.ttf": (
        "https://github.com/google/fonts/raw/main/ofl/ptsansnarrow/"
        "PT_Sans-Narrow-Web-Bold.ttf"
    ),
    "PTMono-Regular.ttf": (
        "https://github.com/google/fonts/raw/main/ofl/ptmono/PTM55FT.ttf"
    ),
}


def download_and_verify(filename: str, url: str) -> Path:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = resp.read()
    with Image.open(io.BytesIO(data)) as im:
        im.verify()
    out_path = ASSETS_DIR / filename
    out_path.write_bytes(data)
    with Image.open(out_path) as im2:
        print(f"OK  {filename:24s} {im2.size[0]:4d}x{im2.size[1]:<4d} {im2.mode:4s} ({len(data)} Б)")
    return out_path


def main() -> None:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    FONTS_DIR.mkdir(parents=True, exist_ok=True)
    for fname, url in ASSETS_TO_FETCH.items():
        download_and_verify(fname, url)

    for font_name, url in FONTS_TO_FETCH.items():
        req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"]})
        with urllib.request.urlopen(req, timeout=20) as resp:
            (FONTS_DIR / font_name).write_bytes(resp.read())
        print(f"OK  fonts/{font_name}")

    # Текстура потёртого металла корпуса (CC0 Metal038, ambientCG)
    zip_url = "https://ambientcg.com/get?file=Metal038_1K-JPG.zip"
    req = urllib.request.Request(zip_url, headers={"User-Agent": HEADERS["User-Agent"]})
    with urllib.request.urlopen(req, timeout=30) as resp:
        with zipfile.ZipFile(io.BytesIO(resp.read())) as zf:
            for member in zf.namelist():
                if "Color" in member:
                    (ASSETS_DIR / "metal_chassis.jpg").write_bytes(zf.read(member))
                    print("OK  metal_chassis.jpg (ambientCG Metal038 CC0)")
                    break

    # Сохраняем карту Зоны в zone_map.png без изменения пропорций
    raw_map = ASSETS_DIR / "_raw_zone_map.jpg"
    with Image.open(raw_map) as im:
        im.convert("RGB").save(ASSETS_DIR / "zone_map.png", format="PNG")
    raw_map.unlink(missing_ok=True)
    print("Готово: подлинные ресурсы сохранены в assets/")


if __name__ == "__main__":
    main()
