"""
Motor za racunanje pokrivenosti bojom po separacijama.

Rasterizira PDF preko Ghostscript uredaja 'tiffsep', koji za svaku separaciju
(Cyan/Magenta/Yellow/Black + svaka Pantone / spot boja) izbaci 8-bitni TIFF.
U tim TIFF-ovima 255 znaci "nema boje", 0 znaci puni ton, pa se tint dobiva
kao (255 - vrijednost) / 255.

Ovdje se sve drzi u "ink-pozitivnom" obliku: 0 = nema boje, 255 = puni ton.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import fitz
import numpy as np
from PIL import Image
from scipy import ndimage

# ---------------------------------------------------------------------------
# Ghostscript
# ---------------------------------------------------------------------------


def _spakirani_gs() -> list[Path]:
    """Mjesta gdje se nalazi Ghostscript spakiran uz .exe (PyInstaller build)."""
    korijeni = []
    if getattr(sys, "frozen", False):
        # onefile: privremeni _MEIPASS; onedir: mapa pored .exe
        korijeni.append(Path(getattr(sys, "_MEIPASS", "")))
        korijeni.append(Path(sys.executable).resolve().parent)
    korijeni.append(Path(__file__).resolve().parent)
    return [k / "ghostscript" / "bin" / "gswin64c.exe" for k in korijeni if str(k)]


def _sistemski_gs() -> list[Path]:
    return [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ghostscript" / "bin" / "gswin64c.exe",
        Path(r"C:\Program Files\gs"),
        Path(r"C:\Program Files (x86)\gs"),
    ]


def nadji_ghostscript() -> Path:
    """Vrati putanju do gswin64c.exe ili baci GhostscriptNijeNaden."""
    okolina = os.environ.get("POKRIVNOST_GS")
    if okolina and Path(okolina).is_file():
        return Path(okolina)

    # Prvo spakirani Ghostscript (za kolege bez instalacije).
    for kand in _spakirani_gs():
        if kand.is_file():
            return kand

    for kand in _sistemski_gs():
        if kand.is_file():
            return kand
        if kand.is_dir():
            # C:\Program Files\gs\gs10.07.1\bin\gswin64c.exe
            nadeni = sorted(kand.glob("*/bin/gswin64c.exe"))
            if nadeni:
                return nadeni[-1]

    for ime in ("gswin64c", "gswin32c", "gs"):
        put = shutil.which(ime)
        if put:
            return Path(put)

    raise GhostscriptNijeNaden(
        "Ghostscript nije pronaden.\n\n"
        "Instaliraj ga s https://ghostscript.com/releases/gsdnld.html "
        "ili postavi varijablu okoline POKRIVNOST_GS na putanju do gswin64c.exe."
    )


class GhostscriptNijeNaden(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Klasifikacija separacija
# ---------------------------------------------------------------------------

PROCESNE = ("Cyan", "Magenta", "Yellow", "Black")

# Separacije koje su tehnicke (stanca, biganje, dimenzije...) - nisu boja
# koja se stvarno tiska, pa se po defaultu ne broje u pokrivenost.
_TEHNICKE_RIJECI = (
    "CUT", "CUTCONTOUR", "DIE", "DIELINE", "STANCA", "STANC", "NOZ",
    "KISS", "THRU", "CREASE", "BIG", "BIGANJE", "PERF", "PERFO",
    "REG", "REGMARK", "REGISTRATION", "DIM", "DIMENSION", "MASK",
    "SUBSTRAT", "SUBSTRATE", "PODLOGA", "TEHNICK", "TECHNICAL", "INFO",
)


def je_tehnicka(naziv: str) -> bool:
    """Heuristika: je li separacija tehnicka linija, a ne tiskarska boja."""
    cist = re.sub(r"[^A-Z0-9]", "", naziv.upper())
    return any(rijec in cist for rijec in _TEHNICKE_RIJECI)


def vrsta_separacije(naziv: str) -> str:
    if naziv in PROCESNE:
        return "procesna"
    if je_tehnicka(naziv):
        return "tehnicka"
    return "spot"


# ---------------------------------------------------------------------------
# Rasterizacija
# ---------------------------------------------------------------------------

@dataclass
class Separacije:
    """Rasterizirane separacije jedne stranice."""

    ploce: dict[str, np.ndarray]          # naziv -> uint8, 0 = bez boje, 255 = puni ton
    dpi: int
    visina: int
    sirina: int
    stranica: int
    izvor: Path

    @property
    def nazivi(self) -> list[str]:
        """Procesne prvo (CMYK redom), zatim spot, pa tehnicke - svaka grupa abecedno."""
        rang = {"procesna": 0, "spot": 1, "tehnicka": 2}
        def kljuc(n: str):
            v = vrsta_separacije(n)
            return (rang[v], PROCESNE.index(n) if v == "procesna" else 0, n.lower())
        return sorted(self.ploce, key=kljuc)

    def mm_po_pikselu(self) -> float:
        return 25.4 / self.dpi


_RE_PLOCA = re.compile(r"^out\((?P<naziv>.+)\)\.tif$", re.IGNORECASE)


def rasteriziraj(
    pdf: Path,
    stranica: int = 1,
    dpi: int = 300,
    antialias: bool = True,
    gs: Path | None = None,
) -> Separacije:
    """Rasteriziraj jednu stranicu PDF-a u zasebne separacije."""
    gs = gs or nadji_ghostscript()
    radni = Path(tempfile.mkdtemp(prefix="pokrivnost_"))
    try:
        naredba = [
            str(gs),
            "-q",
            "-dNOPAUSE", "-dBATCH", "-dSAFER",
            "-sDEVICE=tiffsep",
            "-dMaxSpots=60",
            f"-dFirstPage={stranica}", f"-dLastPage={stranica}",
            f"-r{dpi}",
            "-dSimulateOverprint=true",
        ]
        if antialias:
            naredba += ["-dTextAlphaBits=4", "-dGraphicsAlphaBits=4"]
        naredba += ["-o", str(radni / "out.tif"), str(pdf)]

        rez = subprocess.run(
            naredba,
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if rez.returncode != 0:
            poruka = (rez.stderr or rez.stdout or "").strip()
            raise RuntimeError(f"Ghostscript nije uspio (kod {rez.returncode}):\n{poruka[:2000]}")

        ploce: dict[str, np.ndarray] = {}
        for datoteka in sorted(radni.glob("*.tif")):
            m = _RE_PLOCA.match(datoteka.name)
            if not m:
                continue  # out.tif = kompozitni CMYK, ne treba nam
            slika = np.array(Image.open(datoteka).convert("L"))
            ploce[m.group("naziv")] = (255 - slika).astype(np.uint8)

        if not ploce:
            raise RuntimeError(
                "Ghostscript nije izbacio nijednu separaciju. "
                "Je li stranica prazna ili PDF ostecen?"
            )

        prva = next(iter(ploce.values()))
        return Separacije(
            ploce=ploce,
            dpi=dpi,
            visina=prva.shape[0],
            sirina=prva.shape[1],
            stranica=stranica,
            izvor=pdf,
        )
    finally:
        shutil.rmtree(radni, ignore_errors=True)


# ---------------------------------------------------------------------------
# Pronalazenje etiketa
# ---------------------------------------------------------------------------

@dataclass
class Etiketa:
    """Jedna prepoznata etiketa na arku."""

    maska: np.ndarray                      # bool, True = unutar etikete; izrezana na bbox
    bbox: tuple[int, int, int, int]        # (x0, y0, x1, y1) u pikselima, x1/y1 iskljucivo
    izvor_maske: str                       # "stanca (vektor)", "stanca", "grafika" ili "rucno"

    def povrsina_px(self) -> int:
        return int(self.maska.sum())

    def dimenzije_mm(self, dpi: int) -> tuple[float, float]:
        x0, y0, x1, y1 = self.bbox
        return ((x1 - x0) * 25.4 / dpi, (y1 - y0) * 25.4 / dpi)

    def povrsina_mm2(self, dpi: int) -> float:
        return self.povrsina_px() * (25.4 / dpi) ** 2


def _ocjena_stanca(ploca: np.ndarray, prag: int = 26) -> float:
    """
    Koliko separacija "lici" na stanc liniju.

    Stanc je tanka zatvorena kontura: malo piksela boje, ali ograduje veliku
    povrsinu. Pune plohe (npr. SUBSTRAT) ne ogradnuju nista pa dobiju ocjenu ~0.
    """
    linije = ploca > prag
    udio = float(linije.mean())
    if not (0.00002 < udio < 0.20):
        return 0.0
    unutra = ndimage.binary_fill_holes(linije) & ~linije
    return float(unutra.sum()) / float(linije.sum())


def nadji_stanc_separacije(sep: Separacije) -> list[str]:
    """Separacije koje izgledaju kao stanc linija, najbolji kandidat prvi."""
    ocjene = [(n, _ocjena_stanca(p)) for n, p in sep.ploce.items()]
    ocjene = [(n, o) for n, o in ocjene if o >= 3.0]
    ocjene.sort(key=lambda t: t[1], reverse=True)
    return [n for n, _ in ocjene]


def maska_grafike(sep: Separacije, prag: int = 26) -> np.ndarray:
    """Gdje na arku uopce ima tiskarske boje (bez tehnickih separacija)."""
    graf = np.zeros((sep.visina, sep.sirina), dtype=bool)
    for naziv, ploca in sep.ploce.items():
        if vrsta_separacije(naziv) != "tehnicka":
            graf |= ploca > prag
    return graf


def _od_maske(maska: np.ndarray, izvor: str) -> Etiketa:
    """Napravi Etiketu iz pune maske stranice, cuvajuci samo izrez oko oblika."""
    yr, xr = ndimage.find_objects(maska.astype(np.uint8))[0]
    return Etiketa(
        maska=np.ascontiguousarray(maska[yr, xr]),
        bbox=(xr.start, yr.start, xr.stop, yr.stop),
        izvor_maske=izvor,
    )


def _maska_putanje(stranica: fitz.Page, crtez: dict, dpi: int, sirina: int, visina: int) -> np.ndarray:
    """Rasteriziraj jednu vektorsku putanju kao popunjenu masku."""
    pomocni = fitz.open()
    try:
        p = pomocni.new_page(width=stranica.rect.width, height=stranica.rect.height)
        oblik = p.new_shape()
        for stavka in crtez["items"]:
            vrsta = stavka[0]
            if vrsta == "l":
                oblik.draw_line(stavka[1], stavka[2])
            elif vrsta == "c":
                oblik.draw_bezier(stavka[1], stavka[2], stavka[3], stavka[4])
            elif vrsta == "re":
                oblik.draw_rect(stavka[1])
            elif vrsta == "qu":
                oblik.draw_quad(stavka[1])
        oblik.finish(fill=(0, 0, 0), color=None, closePath=True)
        oblik.commit()
        pix = p.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY, alpha=False)
        sirovo = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width) < 128
    finally:
        pomocni.close()

    # Ghostscript i MuPDF znaju zaokruziti dimenziju za piksel - poravnaj.
    maska = np.zeros((visina, sirina), dtype=bool)
    h = min(visina, sirovo.shape[0])
    w = min(sirina, sirovo.shape[1])
    maska[:h, :w] = sirovo[:h, :w]
    return maska


def nadji_etikete_vektor(
    sep: Separacije,
    stranica: fitz.Page,
    stanc: str | None = None,
    min_udio_povrsine: float = 0.002,
    prag: int = 26,
    min_poklapanje: float = 0.5,
    max_kandidata: int = 40,
) -> list[Etiketa]:
    """
    Nadi etikete iz same vektorske putanje stanc noza u PDF-u.

    Najtocniji nacin: uzima se stvarna geometrija konture, sa svim krivuljama,
    pa zaobljene i nepravilne etikete (kolerete) dobiju tocan oblik. Kotirne
    linije se odbacuju jer im rub ne lezi na stanc separaciji.
    """
    if stanc is None:
        kandidati_sep = nadji_stanc_separacije(sep)
        if not kandidati_sep:
            return []
        stanc = kandidati_sep[0]

    stanc_boja = sep.ploce[stanc] > prag
    min_px = max(64, int(min_udio_povrsine * sep.visina * sep.sirina))
    min_pt2 = min_px * (72.0 / sep.dpi) ** 2

    crtezi = [
        d for d in stranica.get_drawings()
        if "s" in d["type"] and d["rect"].width * d["rect"].height >= min_pt2
    ]
    crtezi.sort(key=lambda d: -(d["rect"].width * d["rect"].height))

    etikete: list[Etiketa] = []
    for crtez in crtezi[:max_kandidata]:
        maska = _maska_putanje(stranica, crtez, sep.dpi, sep.sirina, sep.visina)
        if maska.sum() < min_px:
            continue
        rub = maska & ~ndimage.binary_erosion(maska, iterations=2)
        if rub.sum() == 0:
            continue
        if float((rub & stanc_boja).sum()) / float(rub.sum()) < min_poklapanje:
            continue  # kotirna ili radijusna linija, nije stanc kontura
        nova = _od_maske(maska, "stanca (vektor)")
        if any(_unutar(nova.bbox, p.bbox) for p in etikete):
            continue  # ista kontura nacrtana dvaput (npr. i obris i punjenje)
        etikete.append(nova)

    etikete.sort(key=lambda e: e.povrsina_px(), reverse=True)
    return etikete


def nadji_etikete(
    sep: Separacije,
    nacin: str = "auto",
    stranica: fitz.Page | None = None,
    stanc: str | None = None,
    min_udio_povrsine: float = 0.002,
    prag: int = 26,
    podrucje: tuple[int, int, int, int] | None = None,
) -> list[Etiketa]:
    """
    Nadi etikete na arku. Maska je tocan oblik etikete, ne pravokutnik, pa
    zaobljene i nepravilne etikete (npr. kolerete) rade jednako kao kvadratne.

    nacin="auto"    - vektorska stanca, pa rasterska, pa grafika.
    nacin="vektor"  - iz vektorske putanje stanc noza. Najtocnije.
    nacin="stanca"  - rasterski, iz stanc separacije. Za spljostene PDF-ove.
    nacin="grafika" - iz opsega otisnute grafike. Kad stance uopce nema;
                      ukljucuje i napust (bleed), pa je nesto veca od stance.

    podrucje ogranicava pretragu na (x0, y0, x1, y1) - korisno kad korisnik
    misem grubo oznaci etiketu pa se unutar toga trazi tocna kontura.
    """
    if nacin in ("auto", "vektor") and stranica is not None:
        nadene = nadji_etikete_vektor(
            sep, stranica, stanc=stanc, min_udio_povrsine=min_udio_povrsine, prag=prag
        )
        if podrucje:
            nadene = [e for e in nadene if _unutar(e.bbox, podrucje)]
        if nadene or nacin == "vektor":
            return nadene

    min_px = max(64, int(min_udio_povrsine * sep.visina * sep.sirina))

    def unutar_podrucja(m: np.ndarray) -> np.ndarray:
        if not podrucje:
            return m
        x0, y0, x1, y1 = podrucje
        izrez = np.zeros_like(m)
        izrez[y0:y1, x0:x1] = m[y0:y1, x0:x1]
        return izrez

    grafika = unutar_podrucja(maska_grafike(sep, prag))

    def po_grafici() -> list[Etiketa]:
        blob = ndimage.binary_closing(grafika, structure=np.ones((3, 3)), iterations=6)
        blob = ndimage.binary_fill_holes(blob)
        return _komponente(blob, min_px, "grafika")

    if nacin == "grafika":
        return po_grafici()

    if stanc is None:
        kandidati = nadji_stanc_separacije(sep)
        if not kandidati:
            return po_grafici() if nacin == "auto" else []
        stanc = kandidati[0]

    linije = unutar_podrucja(sep.ploce[stanc] > prag)
    if not linije.any():
        return po_grafici() if nacin == "auto" else []

    # Male pukotine u konturi zatvori, inace popunjavanje "iscuri" van.
    zatvoreno = ndimage.binary_closing(linije, structure=np.ones((3, 3)), iterations=2)
    unutrasnjosti = ndimage.binary_fill_holes(zatvoreno) & ~zatvoreno

    oznaceno, broj = ndimage.label(unutrasnjosti)
    if broj == 0:
        return []

    # Kotirne i radijusne linije su cesto u istoj separaciji kao stanca i znaju
    # prelaziti preko etikete, pa joj rascjepkaju unutrasnjost. Zadrzi samo
    # dijelove na kojima stvarno ima grafike - time otpadaju kotirni okviri.
    povrsine = ndimage.sum_labels(np.ones_like(oznaceno, dtype=np.float32), oznaceno, range(1, broj + 1))
    s_grafikom = ndimage.sum_labels(grafika.astype(np.float32), oznaceno, range(1, broj + 1))
    udio_grafike = np.divide(s_grafikom, povrsine, out=np.zeros_like(povrsine), where=povrsine > 0)

    zadrzi = udio_grafike >= 0.05
    if not zadrzi.any():
        zadrzi[int(np.argmax(povrsine))] = True  # bez grafike: uzmi najvecu konturu

    jezgra = np.isin(oznaceno, np.nonzero(zadrzi)[0] + 1)

    # Spoji natrag dijelove razdvojene tankim kotirnim linijama. Zatvaranje
    # premoscuje procjepe uze od ~2*iteracija piksela, a vanjski rub ostavlja
    # gdje je bio.
    spojeno = ndimage.binary_closing(jezgra, structure=np.ones((3, 3)), iterations=4)
    spojeno = ndimage.binary_fill_holes(spojeno)
    nadene = _komponente(spojeno, min_px, "stanca")
    return nadene if (nadene or nacin != "auto") else po_grafici()


def _unutar(bbox: tuple[int, int, int, int], podrucje: tuple[int, int, int, int]) -> bool:
    """Presijeca li bbox oznaceno podrucje barem polovicom svoje povrsine."""
    x0, y0, x1, y1 = bbox
    px0, py0, px1, py1 = podrucje
    prekrivanje = max(0, min(x1, px1) - max(x0, px0)) * max(0, min(y1, py1) - max(y0, py0))
    return prekrivanje >= 0.5 * max(1, (x1 - x0) * (y1 - y0))


def _komponente(maska: np.ndarray, min_px: int, izvor: str) -> list[Etiketa]:
    oznaceno, broj = ndimage.label(maska)
    etikete = []
    for idx in range(1, broj + 1):
        dio = oznaceno == idx
        if dio.sum() >= min_px:
            etikete.append(_od_maske(dio, izvor))
    etikete.sort(key=lambda e: e.povrsina_px(), reverse=True)
    return etikete


def etiketa_iz_pravokutnika(sep: Separacije, x0: int, y0: int, x1: int, y1: int) -> Etiketa:
    """Rucno oznacen pravokutnik kao etiketa."""
    x0, x1 = sorted((max(0, x0), min(sep.sirina, x1)))
    y0, y1 = sorted((max(0, y0), min(sep.visina, y1)))
    if x1 - x0 < 2 or y1 - y0 < 2:
        raise ValueError("Označeno područje je premalo.")
    maska = np.ones((y1 - y0, x1 - x0), dtype=bool)
    return Etiketa(maska=maska, bbox=(x0, y0, x1, y1), izvor_maske="ručno")


# ---------------------------------------------------------------------------
# Pokrivenost
# ---------------------------------------------------------------------------

@dataclass
class RedPokrivenosti:
    naziv: str
    vrsta: str            # procesna / spot / tehnicka
    pokrivenost: float    # % povrsine etikete, tonski ponderirano
    povrsina_s_bojom: float  # % povrsine na kojoj uopce ima boje
    max_ton: float        # najjaci ton na etiketi, %


@dataclass
class Rezultat:
    redovi: list[RedPokrivenosti]
    ukljucene: set[str]
    povrsina_mm2: float
    sirina_mm: float
    visina_mm: float
    dpi: int
    max_tac: float                       # najveci zbroj svih boja u jednoj tocki, %
    izvor: Path = field(default=Path())
    stranica: int = 1

    @property
    def tac(self) -> float:
        """Ukupna pokrivenost (Total Area Coverage) - zbroj ukljucenih separacija."""
        return sum(r.pokrivenost for r in self.redovi if r.naziv in self.ukljucene)


def izracunaj(
    sep: Separacije,
    etiketa: Etiketa,
    ukljucene: set[str] | None = None,
) -> Rezultat:
    """Izracunaj pokrivenost po separacijama unutar maske etikete."""
    x0, y0, x1, y1 = etiketa.bbox
    podmaska = etiketa.maska
    ukupno_px = int(podmaska.sum())
    if ukupno_px == 0:
        raise ValueError("Označeno područje je prazno.")

    if ukljucene is None:
        ukljucene = {n for n in sep.ploce if vrsta_separacije(n) != "tehnicka"}

    redovi: list[RedPokrivenosti] = []
    zbroj_tona = np.zeros(ukupno_px, dtype=np.float32)

    for naziv in sep.nazivi:
        tonovi = sep.ploce[naziv][y0:y1, x0:x1][podmaska].astype(np.float32) / 255.0
        redovi.append(
            RedPokrivenosti(
                naziv=naziv,
                vrsta=vrsta_separacije(naziv),
                pokrivenost=float(tonovi.mean()) * 100.0,
                povrsina_s_bojom=float((tonovi > 0).mean()) * 100.0,
                max_ton=float(tonovi.max()) * 100.0,
            )
        )
        if naziv in ukljucene:
            zbroj_tona += tonovi

    sirina_mm, visina_mm = etiketa.dimenzije_mm(sep.dpi)
    return Rezultat(
        redovi=redovi,
        ukljucene=set(ukljucene),
        povrsina_mm2=etiketa.povrsina_mm2(sep.dpi),
        sirina_mm=sirina_mm,
        visina_mm=visina_mm,
        dpi=sep.dpi,
        max_tac=float(zbroj_tona.max()) * 100.0 if zbroj_tona.size else 0.0,
        izvor=sep.izvor,
        stranica=sep.stranica,
    )
