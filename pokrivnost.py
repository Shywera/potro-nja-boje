"""
Pokrivnost - mjerenje pokrivenosti bojom na etiketi.

Otvori PDF, program sam pronađe etikete po stanc nožu (i zaobljene i nepravilne),
pa za označenu etiketu izračuna pokrivenost po svakoj separaciji: CMYK i Pantone.

Pokretanje:  python pokrivnost.py
"""

from __future__ import annotations

import csv
import queue
import sys
import threading
import traceback
from dataclasses import dataclass
from pathlib import Path

import fitz
import numpy as np
import tkinter as tk
from PIL import Image, ImageTk
from tkinter import filedialog, messagebox, ttk

import separacije as sep_modul
from separacije import (
    Etiketa,
    GhostscriptNijeNaden,
    Rezultat,
    Separacije,
    etiketa_iz_pravokutnika,
    izracunaj,
    nadji_etikete,
    nadji_stanc_separacije,
    rasteriziraj,
    vrsta_separacije,
)

PREGLED_DPI = 150
BOJA_OBRIS = "#2f7fd1"
BOJA_ODABRAN = "#18a558"


def _pocetna_mapa() -> Path:
    """Mapa u kojoj program na startu traži PDF-ove.

    Kad je zapakiran u .exe, `__file__` pokazuje u internu mapu PyInstallera,
    pa umjesto toga gledamo mapu pored .exe (a to je i mjesto gdje kolega drži
    program). U razvoju je to mapa sa skriptom.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


@dataclass
class Dokument:
    """Sve što je učitano za jedan PDF."""

    putanja: Path
    doc: fitz.Document
    stranica: int = 1
    sep: Separacije | None = None
    etikete: list[Etiketa] = None
    odabrana: int = -1


class Aplikacija(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Pokrivnost - pokrivenost bojom po separacijama")
        self.geometry("1360x880")
        self.minsize(1050, 640)

        self.dokument: Dokument | None = None
        self.rezultat: Rezultat | None = None
        self._zadnja_etiketa: Etiketa | None = None
        # Ručne odluke korisnika o tome ide li separacija u zbroj; što nije
        # ovdje, ravna se po vrsti separacije (tehničke ne idu).
        self.odluke: dict[str, bool] = {}
        self.mapa: Path = _pocetna_mapa()

        # Potrošnja boje (kg / 1000 araka). Boja pada samo na etikete, pa je
        # ključan broj etiketa na arku; dimenzija arka i napust služe samo za
        # procjenu tog broja. Konstanta = kg/1000 pri 100% pokrivenosti po m².
        self.var_arak_w = tk.StringVar()
        self.var_arak_h = tk.StringVar()
        self.var_nap_l = tk.StringVar(value="0")
        self.var_nap_d = tk.StringVar(value="0")
        self.var_nap_g = tk.StringVar(value="0")
        self.var_nap_dol = tk.StringVar(value="0")
        self.var_broj = tk.StringVar(value="1")
        self.var_konst = tk.StringVar(value="1.0")

        self._pregled: Image.Image | None = None      # render stranice, PREGLED_DPI
        self._prikaz: ImageTk.PhotoImage | None = None
        self._smjestaj = (0, 0, 1, 1)                 # ox, oy, širina, visina prikaza
        self._vuci_od: tuple[int, int] | None = None
        self._okvir_id: int | None = None

        self._red = queue.Queue()
        self._posao_traje = False

        self._izgradi_sucelje()
        for var in (self.var_arak_w, self.var_arak_h, self.var_nap_l, self.var_nap_d,
                    self.var_nap_g, self.var_nap_dol, self.var_broj, self.var_konst):
            var.trace_add("write", lambda *_a: self._preracunaj_potrosnju())
        self.after(100, self._provjeri_red)
        self._ucitaj_mapu(self.mapa)

    # ------------------------------------------------------------------ UI

    def _izgradi_sucelje(self) -> None:
        alatna = ttk.Frame(self, padding=(8, 6))
        alatna.pack(side=tk.TOP, fill=tk.X)

        ttk.Button(alatna, text="Otvori PDF…", command=self.otvori_pdf).pack(side=tk.LEFT)
        ttk.Button(alatna, text="Otvori mapu…", command=self.otvori_mapu).pack(side=tk.LEFT, padx=(6, 14))

        ttk.Label(alatna, text="Stranica:").pack(side=tk.LEFT)
        self.var_stranica = tk.StringVar(value="1")
        self.izbor_stranice = ttk.Combobox(
            alatna, textvariable=self.var_stranica, width=5, state="readonly", values=["1"]
        )
        self.izbor_stranice.pack(side=tk.LEFT, padx=(4, 14))
        self.izbor_stranice.bind("<<ComboboxSelected>>", lambda _e: self._promijeni_stranicu())

        ttk.Label(alatna, text="Rezolucija:").pack(side=tk.LEFT)
        self.var_dpi = tk.StringVar(value="300")
        ttk.Combobox(
            alatna, textvariable=self.var_dpi, width=6, state="readonly",
            values=["150", "300", "600"],
        ).pack(side=tk.LEFT, padx=(4, 14))

        ttk.Label(alatna, text="Traži etikete:").pack(side=tk.LEFT)
        self.var_nacin = tk.StringVar(value="auto")
        ttk.Combobox(
            alatna, textvariable=self.var_nacin, width=10, state="readonly",
            values=["auto", "vektor", "stanca", "grafika"],
        ).pack(side=tk.LEFT, padx=(4, 14))

        ttk.Button(alatna, text="Analiziraj", command=self.analiziraj).pack(side=tk.LEFT)
        ttk.Button(alatna, text="Obradi cijelu mapu…", command=self.obradi_mapu).pack(side=tk.LEFT, padx=6)

        glavni = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        glavni.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 6))

        # --- popis datoteka
        lijevo = ttk.Frame(glavni)
        ttk.Label(lijevo, text="PDF-ovi u mapi", padding=(0, 4)).pack(anchor="w")
        self.popis = tk.Listbox(lijevo, exportselection=False, activestyle="none")
        self.popis.pack(fill=tk.BOTH, expand=True)
        self.popis.bind("<<ListboxSelect>>", self._odabir_datoteke)
        glavni.add(lijevo, weight=0)

        # --- pregled
        sredina = ttk.Frame(glavni)
        self.platno = tk.Canvas(sredina, background="#4a4a4a", highlightthickness=0, cursor="crosshair")
        self.platno.pack(fill=tk.BOTH, expand=True)
        self.platno.bind("<Configure>", lambda _e: self._nacrtaj())
        self.platno.bind("<ButtonPress-1>", self._misem_pritisak)
        self.platno.bind("<B1-Motion>", self._misem_povlacenje)
        self.platno.bind("<ButtonRelease-1>", self._misem_otpust)
        ttk.Label(
            sredina,
            text="Klik na etiketu = odaberi ju.   Povlačenje mišem = ručno označi područje.",
            padding=(2, 4),
        ).pack(anchor="w")
        glavni.add(sredina, weight=1)

        # --- rezultati
        desno = ttk.Frame(glavni, width=565)
        desno.pack_propagate(False)

        self.oznaka_etikete = ttk.Label(desno, text="Nema učitane etikete", font=("Segoe UI", 10, "bold"))
        self.oznaka_etikete.pack(anchor="w", pady=(4, 2))
        self.oznaka_izvora = ttk.Label(desno, text="", foreground="#555")
        self.oznaka_izvora.pack(anchor="w", pady=(0, 6))

        self._izgradi_potrosnju(desno)

        stupci = ("ukljuci", "naziv", "vrsta", "pokrivenost", "sbojom", "maks", "kg1000")
        self.tablica = ttk.Treeview(desno, columns=stupci, show="headings", height=14)
        for kljuc, naslov, sirina, poravnanje in (
            ("ukljuci", "✓", 26, "center"),
            ("naziv", "Separacija", 140, "w"),
            ("vrsta", "Vrsta", 58, "w"),
            ("pokrivenost", "Pokriv. %", 66, "e"),
            ("sbojom", "S bojom %", 66, "e"),
            ("maks", "Maks. %", 54, "e"),
            ("kg1000", "kg/1000", 78, "e"),
        ):
            self.tablica.heading(kljuc, text=naslov)
            self.tablica.column(kljuc, width=sirina, anchor=poravnanje, stretch=False)
        self.tablica.pack(fill=tk.BOTH, expand=True)
        self.tablica.bind("<Button-1>", self._klik_tablica)
        self.tablica.tag_configure("iskljuceno", foreground="#999")

        ttk.Label(
            desno,
            text="Klik na ✓ uključuje ili isključuje separaciju iz zbroja.",
            foreground="#555",
        ).pack(anchor="w", pady=(4, 6))

        self.oznaka_zbroja = ttk.Label(desno, text="", font=("Segoe UI", 11, "bold"))
        self.oznaka_zbroja.pack(anchor="w")
        self.oznaka_potrosnja = ttk.Label(desno, text="", font=("Segoe UI", 11, "bold"), foreground="#18509b")
        self.oznaka_potrosnja.pack(anchor="w", pady=(2, 0))
        self.oznaka_detalja = ttk.Label(desno, text="", foreground="#555")
        self.oznaka_detalja.pack(anchor="w", pady=(0, 8))

        izvoz = ttk.Frame(desno)
        izvoz.pack(anchor="w")
        ttk.Button(izvoz, text="Izvezi CSV", command=self.izvezi_csv).pack(side=tk.LEFT)
        ttk.Button(izvoz, text="Izvezi Excel", command=self.izvezi_excel).pack(side=tk.LEFT, padx=6)
        ttk.Button(izvoz, text="Kopiraj", command=self.kopiraj).pack(side=tk.LEFT)

        glavni.add(desno, weight=0)

        self.traka = ttk.Label(self, text="Spremno.", relief=tk.SUNKEN, anchor="w", padding=(8, 3))
        self.traka.pack(side=tk.BOTTOM, fill=tk.X)

    def _izgradi_potrosnju(self, roditelj) -> None:
        okvir = ttk.LabelFrame(roditelj, text="Potrošnja boje (kg / 1000 araka)", padding=(8, 4))
        okvir.pack(fill=tk.X, pady=(0, 8))

        # Broj etiketa na arku - glavni pokretač računa.
        ttk.Label(okvir, text="Broj etiketa/arku:").grid(row=0, column=0, sticky="w")
        red_broj = ttk.Frame(okvir)
        red_broj.grid(row=0, column=1, sticky="w")
        ttk.Entry(red_broj, textvariable=self.var_broj, width=7).pack(side=tk.LEFT)
        ttk.Button(red_broj, text="≈ iz arka", width=9,
                   command=self._procijeni_broj_etiketa).pack(side=tk.LEFT, padx=(6, 0))

        # Konstanta
        ttk.Label(okvir, text="Konstanta:").grid(row=1, column=0, sticky="w", pady=(4, 0))
        red_konst = ttk.Frame(okvir)
        red_konst.grid(row=1, column=1, sticky="w", pady=(4, 0))
        ttk.Entry(red_konst, textvariable=self.var_konst, width=7).pack(side=tk.LEFT)
        ttk.Label(red_konst, text="kg/1000 pri 100% po m²").pack(side=tk.LEFT, padx=(4, 0))

        self.oznaka_potrosnja_povr = ttk.Label(okvir, text="", foreground="#555")
        self.oznaka_potrosnja_povr.grid(row=2, column=0, columnspan=2, sticky="w", pady=(5, 0))

        # --- procjena broja etiketa iz dimenzije arka (nije obavezno) ---
        procjena = ttk.LabelFrame(okvir, text="Procjena broja etiketa iz arka", padding=(6, 3))
        procjena.grid(row=3, column=0, columnspan=2, sticky="we", pady=(6, 0))

        ttk.Label(procjena, text="Arak Š×V (mm):").grid(row=0, column=0, sticky="w")
        red_arak = ttk.Frame(procjena)
        red_arak.grid(row=0, column=1, sticky="w")
        ttk.Entry(red_arak, textvariable=self.var_arak_w, width=7).pack(side=tk.LEFT)
        ttk.Label(red_arak, text="×").pack(side=tk.LEFT, padx=3)
        ttk.Entry(red_arak, textvariable=self.var_arak_h, width=7).pack(side=tk.LEFT)

        ttk.Label(procjena, text="Napust (mm):").grid(row=1, column=0, sticky="nw", pady=(4, 0))
        red_nap = ttk.Frame(procjena)
        red_nap.grid(row=1, column=1, sticky="w", pady=(4, 0))
        for stupac, (tekst, var) in enumerate((
            ("lijevo", self.var_nap_l), ("desno", self.var_nap_d),
            ("gore", self.var_nap_g), ("dolje", self.var_nap_dol),
        )):
            r, c = divmod(stupac, 2)
            celija = ttk.Frame(red_nap)
            celija.grid(row=r, column=c, sticky="w", padx=(0, 10), pady=1)
            ttk.Label(celija, text=f"{tekst}:", width=6).pack(side=tk.LEFT)
            ttk.Entry(celija, textvariable=var, width=6).pack(side=tk.LEFT)

        self.oznaka_povrsina = ttk.Label(procjena, text="", foreground="#888")
        self.oznaka_povrsina.grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Label(
            procjena, foreground="#888",
            text="Gruba procjena (mreža). Ispravi broj gore ako treba.",
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(1, 0))

    def _procijeni_broj_etiketa(self) -> None:
        """Procijeni koliko etiketa stane na arak (jednostavna mreža, obje orijentacije)."""
        if not self.rezultat:
            self._status("Prvo označi etiketu, pa procijeni broj po arku.")
            return
        w, h, _ = self._tiskana_povrsina()
        lw, lh = self.rezultat.sirina_mm, self.rezultat.visina_mm
        if w <= 0 or h <= 0 or lw <= 0 or lh <= 0:
            self._status("Za procjenu upiši dimenziju arka (i napust).")
            return
        n_uspravno = int(w // lw) * int(h // lh)
        n_polozeno = int(w // lh) * int(h // lw)
        n = max(n_uspravno, n_polozeno, 1)
        self.var_broj.set(str(n))
        self._status(f"Procjena: ~{n} etiketa po arku (uspravno {n_uspravno}, položeno {n_polozeno}).")

    def _status(self, tekst: str) -> None:
        self.traka.configure(text=tekst)
        self.traka.update_idletasks()

    # --------------------------------------------------------- potrošnja

    @staticmethod
    def _broj(var: tk.StringVar, default: float = 0.0) -> float:
        try:
            tekst = var.get().strip().replace(",", ".")
            return float(tekst) if tekst else default
        except (ValueError, tk.TclError):
            return default

    def _tiskana_povrsina(self) -> tuple[float, float, float]:
        """Vrati (širina_mm, visina_mm, površina_m²) nakon oduzimanja napusta."""
        w = self._broj(self.var_arak_w) - self._broj(self.var_nap_l) - self._broj(self.var_nap_d)
        h = self._broj(self.var_arak_h) - self._broj(self.var_nap_g) - self._broj(self.var_nap_dol)
        povrsina = (w * h) / 1_000_000.0 if w > 0 and h > 0 else 0.0
        return w, h, povrsina

    def _osvjezi_povrsinu(self) -> float:
        w, h, m2 = self._tiskana_povrsina()
        if m2 > 0:
            self.oznaka_povrsina.configure(
                text=f"Tiskana površina: {w:.1f} × {h:.1f} mm = {m2:.4f} m²", foreground="#333"
            )
        else:
            self.oznaka_povrsina.configure(
                text="Tiskana površina: — (upiši dimenziju arka)", foreground="#b00020"
            )
        return m2

    def _preracunaj_potrosnju(self) -> None:
        """Ponovo izračunaj kg/1000 bez rasterizacije (brzo, na promjenu unosa)."""
        self._osvjezi_povrsinu()
        if self.rezultat and self._zadnja_etiketa is not None:
            self._prikazi_rezultat(self._zadnja_etiketa)

    # ------------------------------------------------------- učitavanje

    def otvori_pdf(self) -> None:
        put = filedialog.askopenfilename(
            title="Otvori PDF", initialdir=str(self.mapa),
            filetypes=[("PDF datoteke", "*.pdf"), ("Sve datoteke", "*.*")],
        )
        if put:
            self._ucitaj_mapu(Path(put).parent, odaberi=Path(put))

    def otvori_mapu(self) -> None:
        put = filedialog.askdirectory(title="Odaberi mapu s PDF-ovima", initialdir=str(self.mapa))
        if put:
            self._ucitaj_mapu(Path(put))

    def _ucitaj_mapu(self, mapa: Path, odaberi: Path | None = None) -> None:
        self.mapa = mapa
        self.datoteke = sorted(mapa.glob("*.pdf"))
        self.popis.delete(0, tk.END)
        for d in self.datoteke:
            self.popis.insert(tk.END, d.name)
        if not self.datoteke:
            self._status(f"U mapi {mapa} nema PDF-ova.")
            return
        indeks = self.datoteke.index(odaberi) if odaberi in self.datoteke else 0
        self.popis.selection_clear(0, tk.END)
        self.popis.selection_set(indeks)
        self._ucitaj_pdf(self.datoteke[indeks])

    def _odabir_datoteke(self, _dog) -> None:
        odabir = self.popis.curselection()
        if odabir:
            self._ucitaj_pdf(self.datoteke[odabir[0]])

    def _ucitaj_pdf(self, putanja: Path) -> None:
        if self._posao_traje:
            return
        if self.dokument:
            self.dokument.doc.close()
        try:
            doc = fitz.open(putanja)
        except Exception as greska:
            messagebox.showerror("Greška", f"Ne mogu otvoriti {putanja.name}:\n{greska}")
            return

        self.dokument = Dokument(putanja=putanja, doc=doc, etikete=[])
        self.rezultat = None
        self.odluke.clear()
        self.izbor_stranice.configure(values=[str(i + 1) for i in range(len(doc))])
        self.var_stranica.set("1")

        # Prvi put ponudi dimenziju arka po veličini stranice (korisnik ju ispravi
        # na stvarni tiskovni arak); kasnije ne diramo ono što je upisao.
        if not self.var_arak_w.get().strip():
            r = doc[0].mediabox
            self.var_arak_w.set(f"{r.width * 25.4 / 72:.0f}")
            self.var_arak_h.set(f"{r.height * 25.4 / 72:.0f}")
        self._pripremi_pregled()
        self._ocisti_rezultate()
        self.analiziraj()

    def _promijeni_stranicu(self) -> None:
        if self.dokument:
            self.dokument.stranica = int(self.var_stranica.get())
            self.dokument.etikete = []
            self.dokument.odabrana = -1
            self.dokument.sep = None
            self._pripremi_pregled()
            self._ocisti_rezultate()
            self.analiziraj()

    def _pripremi_pregled(self) -> None:
        d = self.dokument
        pix = d.doc[d.stranica - 1].get_pixmap(dpi=PREGLED_DPI, alpha=False)
        self._pregled = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        self._nacrtaj()

    # ---------------------------------------------------------- analiza

    def analiziraj(self) -> None:
        if not self.dokument or self._posao_traje:
            return
        d = self.dokument
        dpi = int(self.var_dpi.get())
        nacin = self.var_nacin.get()
        self._posao_traje = True
        self._status(f"Rasteriziram separacije na {dpi} dpi…")

        def posao():
            try:
                sep = rasteriziraj(d.putanja, stranica=d.stranica, dpi=dpi)
                pomocni = fitz.open(d.putanja)
                try:
                    etikete = nadji_etikete(sep, nacin=nacin, stranica=pomocni[d.stranica - 1])
                finally:
                    pomocni.close()
                self._red.put(("analiza", sep, etikete))
            except Exception as greska:
                self._red.put(("greska", greska, traceback.format_exc()))

        threading.Thread(target=posao, daemon=True).start()

    def _provjeri_red(self) -> None:
        try:
            while True:
                poruka = self._red.get_nowait()
                self._obradi_poruku(poruka)
        except queue.Empty:
            pass
        self.after(100, self._provjeri_red)

    def _obradi_poruku(self, poruka) -> None:
        vrsta = poruka[0]
        if vrsta == "analiza":
            _, sep, etikete = poruka
            self._posao_traje = False
            self.dokument.sep = sep
            self.dokument.etikete = etikete
            self.dokument.odabrana = 0 if etikete else -1
            stanc = nadji_stanc_separacije(sep)
            opis = f"stanca: {stanc[0]}" if stanc else "stanca nije pronađena"
            self._status(
                f"{len(sep.ploce)} separacija, {len(etikete)} etiketa ({opis}). "
                f"{sep.sirina}×{sep.visina} px @ {sep.dpi} dpi."
            )
            if etikete:
                self._izracunaj_odabranu()
            else:
                self._ocisti_rezultate()
                self._status(self.traka.cget("text") + "  Označi etiketu mišem.")
            self._nacrtaj()

        elif vrsta == "greska":
            self._posao_traje = False
            _, greska, detalji = poruka
            self._status("Greška.")
            if isinstance(greska, GhostscriptNijeNaden):
                messagebox.showerror("Ghostscript nije pronađen", str(greska))
            else:
                messagebox.showerror("Greška", f"{greska}\n\n{detalji[-1500:]}")

        elif vrsta == "mapa_gotovo":
            self._posao_traje = False
            _, cilj, broj = poruka
            self._status(f"Obrađeno {broj} datoteka → {cilj}")
            messagebox.showinfo("Gotovo", f"Obrađeno {broj} datoteka.\n\nSpremljeno u:\n{cilj}")

        elif vrsta == "napredak":
            self._status(poruka[1])

    def _izracunaj_odabranu(self) -> None:
        d = self.dokument
        if not d or not d.sep or d.odabrana < 0 or d.odabrana >= len(d.etikete):
            return
        etiketa = d.etikete[d.odabrana]
        ukljucene = {
            n for n in d.sep.ploce
            if self.odluke.get(n, vrsta_separacije(n) != "tehnicka")
        }
        try:
            self.rezultat = izracunaj(d.sep, etiketa, ukljucene=ukljucene)
        except ValueError as greska:
            messagebox.showwarning("Prazno područje", str(greska))
            return
        self._prikazi_rezultat(etiketa)

    def _prikazi_rezultat(self, etiketa: Etiketa) -> None:
        r = self.rezultat
        self._zadnja_etiketa = etiketa
        self.oznaka_etikete.configure(
            text=f"Etiketa {r.sirina_mm:.1f} × {r.visina_mm:.1f} mm    ({r.povrsina_mm2:.0f} mm²)"
        )
        self.oznaka_izvora.configure(text=f"Oblik: {etiketa.izvor_maske}   ·   mjereno na {r.dpi} dpi")

        self._osvjezi_povrsinu()   # osvježi procjenu površine arka
        konst = self._broj(self.var_konst, 1.0)
        broj = int(self._broj(self.var_broj, 1.0))
        # Boja pada samo na etikete: površina za boju = broj etiketa × površina jedne.
        povrsina_boje_m2 = broj * r.povrsina_mm2 / 1_000_000.0
        vrijedi = broj > 0
        ukupno_kg = 0.0

        self.tablica.delete(*self.tablica.get_children())
        for red in r.redovi:
            ukljucen = red.naziv in r.ukljucene
            kg = red.pokrivenost / 100.0 * povrsina_boje_m2 * konst
            if ukljucen:
                ukupno_kg += kg
            self.tablica.insert(
                "", tk.END,
                values=(
                    "✓" if ukljucen else "",
                    red.naziv,
                    red.vrsta,
                    f"{red.pokrivenost:.2f}",
                    f"{red.povrsina_s_bojom:.2f}",
                    f"{red.max_ton:.0f}",
                    f"{kg:.4f}" if vrijedi else "—",
                ),
                tags=() if ukljucen else ("iskljuceno",),
            )

        self.oznaka_zbroja.configure(text=f"Ukupna pokrivenost (TAC): {r.tac:.2f} %")
        if vrijedi:
            self.oznaka_potrosnja.configure(
                text=f"Ukupna potrošnja: {ukupno_kg:.4f} kg / 1000 araka   "
                     f"({broj} et. × {r.povrsina_mm2 / 1e6:.4f} m²)"
            )
        else:
            self.oznaka_potrosnja.configure(text="Ukupna potrošnja: — (upiši broj etiketa)")
        self.oznaka_detalja.configure(
            text=f"Najveći zbroj boja u jednoj točki: {r.max_tac:.0f} %   ·   "
                 f"{len([x for x in r.redovi if x.naziv in r.ukljucene])} boja u zbroju"
        )

    def _ocisti_rezultate(self) -> None:
        self.rezultat = None
        self._zadnja_etiketa = None
        self.tablica.delete(*self.tablica.get_children())
        self.oznaka_etikete.configure(text="Nema označene etikete")
        self.oznaka_izvora.configure(text="")
        self.oznaka_zbroja.configure(text="")
        self.oznaka_potrosnja.configure(text="")
        self.oznaka_detalja.configure(text="")

    def _klik_tablica(self, dogadaj) -> None:
        if not self.rezultat:
            return
        if self.tablica.identify_region(dogadaj.x, dogadaj.y) != "cell":
            return
        if self.tablica.identify_column(dogadaj.x) != "#1":
            return
        stavka = self.tablica.identify_row(dogadaj.y)
        if not stavka:
            return
        naziv = self.tablica.item(stavka, "values")[1]
        trenutno = naziv in self.rezultat.ukljucene
        self.odluke[naziv] = not trenutno
        self._izracunaj_odabranu()

    # ------------------------------------------------------------ pregled

    def _nacrtaj(self) -> None:
        self.platno.delete("all")
        if self._pregled is None:
            return
        pw = max(1, self.platno.winfo_width())
        ph = max(1, self.platno.winfo_height())
        slika = self._pregled

        omjer = min(pw / slika.width, ph / slika.height)
        dw = max(1, int(slika.width * omjer))
        dh = max(1, int(slika.height * omjer))
        ox = (pw - dw) // 2
        oy = (ph - dh) // 2
        self._smjestaj = (ox, oy, dw, dh)

        prikaz = slika.resize((dw, dh), Image.LANCZOS)
        d = self.dokument
        if d and d.sep and d.etikete and 0 <= d.odabrana < len(d.etikete):
            prikaz = self._istakni(prikaz, d.etikete[d.odabrana], d.sep)

        self._prikaz = ImageTk.PhotoImage(prikaz)
        self.platno.create_image(ox, oy, anchor="nw", image=self._prikaz)

        if d and d.sep:
            for i, etiketa in enumerate(d.etikete):
                x0, y0, x1, y1 = self._u_platno(etiketa.bbox, d.sep)
                odabrana = i == d.odabrana
                self.platno.create_rectangle(
                    x0, y0, x1, y1,
                    outline=BOJA_ODABRAN if odabrana else BOJA_OBRIS,
                    width=2 if odabrana else 1,
                    dash=() if odabrana else (4, 3),
                )
                self.platno.create_text(
                    x0 + 3, y0 - 9, anchor="w", text=f"{i + 1}",
                    fill=BOJA_ODABRAN if odabrana else BOJA_OBRIS,
                    font=("Segoe UI", 9, "bold"),
                )

    def _istakni(self, prikaz: Image.Image, etiketa: Etiketa, sep: Separacije) -> Image.Image:
        """Zeleno osjenčaj točan oblik odabrane etikete."""
        _, _, dw, dh = self._smjestaj
        x0, y0, x1, y1 = etiketa.bbox
        sx, sy = dw / sep.sirina, dh / sep.visina
        px0, py0 = int(x0 * sx), int(y0 * sy)
        px1, py1 = max(px0 + 1, int(x1 * sx)), max(py0 + 1, int(y1 * sy))

        mali = Image.fromarray((etiketa.maska * 255).astype(np.uint8))
        mali = mali.resize((px1 - px0, py1 - py0), Image.NEAREST)
        maska = Image.new("L", prikaz.size, 0)
        maska.paste(mali, (px0, py0))

        # Blaga zelena koprena - dovoljno da se vidi obuhvat, a grafika ostaje čitljiva.
        sloj = Image.new("RGB", prikaz.size, BOJA_ODABRAN)
        return Image.composite(Image.blend(prikaz, sloj, 0.15), prikaz, maska)

    def _u_platno(self, bbox, sep: Separacije):
        ox, oy, dw, dh = self._smjestaj
        x0, y0, x1, y1 = bbox
        return (
            ox + x0 * dw / sep.sirina, oy + y0 * dh / sep.visina,
            ox + x1 * dw / sep.sirina, oy + y1 * dh / sep.visina,
        )

    def _u_separaciju(self, cx: int, cy: int, sep: Separacije) -> tuple[int, int]:
        ox, oy, dw, dh = self._smjestaj
        x = int((cx - ox) / max(1, dw) * sep.sirina)
        y = int((cy - oy) / max(1, dh) * sep.visina)
        return max(0, min(sep.sirina - 1, x)), max(0, min(sep.visina - 1, y))

    # ---------------------------------------------------------------- miš

    def _misem_pritisak(self, dogadaj) -> None:
        self._vuci_od = (dogadaj.x, dogadaj.y)
        if self._okvir_id:
            self.platno.delete(self._okvir_id)
            self._okvir_id = None

    def _misem_povlacenje(self, dogadaj) -> None:
        if not self._vuci_od:
            return
        x0, y0 = self._vuci_od
        if self._okvir_id:
            self.platno.coords(self._okvir_id, x0, y0, dogadaj.x, dogadaj.y)
        else:
            self._okvir_id = self.platno.create_rectangle(
                x0, y0, dogadaj.x, dogadaj.y, outline="#e8b800", width=2, dash=(5, 3)
            )

    def _misem_otpust(self, dogadaj) -> None:
        if not self._vuci_od or not self.dokument or not self.dokument.sep:
            self._vuci_od = None
            return
        x0, y0 = self._vuci_od
        self._vuci_od = None
        if self._okvir_id:
            self.platno.delete(self._okvir_id)
            self._okvir_id = None

        sep = self.dokument.sep
        pomak = abs(dogadaj.x - x0) + abs(dogadaj.y - y0)
        if pomak < 8:
            self._klik_na_etiketu(dogadaj.x, dogadaj.y, sep)
            return

        sx0, sy0 = self._u_separaciju(x0, y0, sep)
        sx1, sy1 = self._u_separaciju(dogadaj.x, dogadaj.y, sep)
        podrucje = (min(sx0, sx1), min(sy0, sy1), max(sx0, sx1), max(sy0, sy1))

        # Prvo pokušaj naći pravu konturu unutar označenog - točnije od pravokutnika.
        pomocni = fitz.open(self.dokument.putanja)
        try:
            unutar = nadji_etikete(
                sep,
                nacin=self.var_nacin.get(),
                stranica=pomocni[self.dokument.stranica - 1],
                podrucje=podrucje,
                min_udio_povrsine=0.0002,
            )
        finally:
            pomocni.close()

        if unutar:
            self.dokument.etikete = unutar
            self.dokument.odabrana = 0
            self._status(f"Unutar označenog pronađena kontura: {unutar[0].izvor_maske}.")
        else:
            try:
                etiketa = etiketa_iz_pravokutnika(sep, *podrucje)
            except ValueError as greska:
                self._status(str(greska))
                return
            self.dokument.etikete = [etiketa]
            self.dokument.odabrana = 0
            self._status("Kontura nije pronađena - mjerim označeni pravokutnik.")

        self._izracunaj_odabranu()
        self._nacrtaj()

    def _klik_na_etiketu(self, cx: int, cy: int, sep: Separacije) -> None:
        x, y = self._u_separaciju(cx, cy, sep)
        for i, etiketa in enumerate(self.dokument.etikete):
            x0, y0, x1, y1 = etiketa.bbox
            if x0 <= x < x1 and y0 <= y < y1 and etiketa.maska[y - y0, x - x0]:
                self.dokument.odabrana = i
                self._izracunaj_odabranu()
                self._nacrtaj()
                return

    # ----------------------------------------------------------------- izvoz

    def _redovi_za_izvoz(self) -> list[list]:
        r = self.rezultat
        konst = self._broj(self.var_konst, 1.0)
        broj = int(self._broj(self.var_broj, 1.0))
        etiketa_m2 = r.povrsina_mm2 / 1_000_000.0
        povrsina_boje_m2 = broj * etiketa_m2
        redovi = [
            ["Datoteka", self.dokument.putanja.name],
            ["Stranica", r.stranica],
            ["Etiketa (mm)", f"{r.sirina_mm:.1f} × {r.visina_mm:.1f}"],
            ["Površina etikete (mm² / m²)", f"{r.povrsina_mm2:.0f} / {etiketa_m2:.5f}"],
            ["Rezolucija (dpi)", r.dpi],
            [],
            ["Broj etiketa na arku", broj],
            ["Površina za boju (m²)", round(povrsina_boje_m2, 5)],
            ["Konstanta (kg/1000 pri 100% po m²)", round(konst, 4)],
            [],
            ["Separacija", "Vrsta", "U zbroju", "Pokrivenost %", "S bojom %", "Maks. ton %", "kg/1000 araka"],
        ]
        ukupno_kg = 0.0
        for red in r.redovi:
            kg = red.pokrivenost / 100.0 * povrsina_boje_m2 * konst
            if red.naziv in r.ukljucene:
                ukupno_kg += kg
            redovi.append([
                red.naziv, red.vrsta, "da" if red.naziv in r.ukljucene else "ne",
                round(red.pokrivenost, 2), round(red.povrsina_s_bojom, 2), round(red.max_ton, 0),
                round(kg, 4),
            ])
        redovi += [
            [],
            ["Ukupna pokrivenost (TAC) %", round(r.tac, 2)],
            ["Najveći zbroj u točki %", round(r.max_tac, 0)],
            ["Ukupna potrošnja (kg / 1000 araka)", round(ukupno_kg, 4)],
        ]
        return redovi

    def izvezi_csv(self) -> None:
        if not self.rezultat:
            return
        put = filedialog.asksaveasfilename(
            title="Spremi CSV", defaultextension=".csv",
            initialfile=f"pokrivnost_{self.dokument.putanja.stem}.csv",
            initialdir=str(self.mapa), filetypes=[("CSV", "*.csv")],
        )
        if not put:
            return
        with open(put, "w", newline="", encoding="utf-8-sig") as dat:
            pisac = csv.writer(dat, delimiter=";")
            for red in self._redovi_za_izvoz():
                pisac.writerow([str(c).replace(".", ",") if isinstance(c, float) else c for c in red])
        self._status(f"Spremljeno: {put}")

    def izvezi_excel(self) -> None:
        if not self.rezultat:
            return
        try:
            from openpyxl import Workbook
        except ImportError:
            messagebox.showerror("openpyxl nedostaje", "Instaliraj ga naredbom:  pip install openpyxl")
            return
        put = filedialog.asksaveasfilename(
            title="Spremi Excel", defaultextension=".xlsx",
            initialfile=f"pokrivnost_{self.dokument.putanja.stem}.xlsx",
            initialdir=str(self.mapa), filetypes=[("Excel", "*.xlsx")],
        )
        if not put:
            return
        wb = Workbook()
        ws = wb.active
        ws.title = "Pokrivnost"
        for red in self._redovi_za_izvoz():
            ws.append(red if red else [None])
        for stupac, sirina in zip("ABCDEFG", (34, 12, 10, 14, 12, 12, 14)):
            ws.column_dimensions[stupac].width = sirina
        wb.save(put)
        self._status(f"Spremljeno: {put}")

    def kopiraj(self) -> None:
        if not self.rezultat:
            return
        redci = ["\t".join(str(c) for c in red) for red in self._redovi_za_izvoz()]
        self.clipboard_clear()
        self.clipboard_append("\n".join(redci))
        self._status("Kopirano u međuspremnik.")

    # ------------------------------------------------------- obrada mape

    def obradi_mapu(self) -> None:
        if self._posao_traje:
            return
        if not self.datoteke:
            messagebox.showinfo("Nema datoteka", "U ovoj mapi nema PDF-ova.")
            return
        try:
            from openpyxl import Workbook
        except ImportError:
            messagebox.showerror("openpyxl nedostaje", "Instaliraj ga naredbom:  pip install openpyxl")
            return

        cilj = filedialog.asksaveasfilename(
            title="Spremi zbirni izvještaj", defaultextension=".xlsx",
            initialfile="pokrivnost_zbirno.xlsx", initialdir=str(self.mapa),
            filetypes=[("Excel", "*.xlsx")],
        )
        if not cilj:
            return

        dpi = int(self.var_dpi.get())
        nacin = self.var_nacin.get()
        datoteke = list(self.datoteke)
        broj = int(self._broj(self.var_broj, 1.0))   # čita tk varijable u glavnoj niti
        konst = self._broj(self.var_konst, 1.0)
        self._posao_traje = True

        def posao():
            wb = Workbook()
            ws = wb.active
            ws.title = "Zbirno"
            ws.append([
                "Datoteka", "Etiketa (mm)", "Površina etikete (mm²)", "Broj etiketa/arku",
                "Separacija", "Vrsta", "U zbroju", "Pokrivenost %", "S bojom %",
                "kg/1000 araka", "TAC %", "Ukupna potrošnja kg/1000",
            ])
            obradeno = 0
            try:
                for i, put in enumerate(datoteke, start=1):
                    self._red.put(("napredak", f"[{i}/{len(datoteke)}] {put.name}…"))
                    try:
                        sep = rasteriziraj(put, stranica=1, dpi=dpi)
                        doc = fitz.open(put)
                        try:
                            etikete = nadji_etikete(sep, nacin=nacin, stranica=doc[0])
                        finally:
                            doc.close()
                        if not etikete:
                            ws.append([put.name, "etiketa nije pronađena"])
                            continue
                        r = izracunaj(sep, etikete[0])
                        dim = f"{r.sirina_mm:.1f} × {r.visina_mm:.1f}"
                        povrsina_boje_m2 = broj * r.povrsina_mm2 / 1_000_000.0
                        ukupno_kg = sum(
                            red.pokrivenost / 100.0 * povrsina_boje_m2 * konst
                            for red in r.redovi if red.naziv in r.ukljucene
                        )
                        for red in r.redovi:
                            kg = red.pokrivenost / 100.0 * povrsina_boje_m2 * konst
                            ws.append([
                                put.name, dim, round(r.povrsina_mm2), broj, red.naziv, red.vrsta,
                                "da" if red.naziv in r.ukljucene else "ne",
                                round(red.pokrivenost, 2), round(red.povrsina_s_bojom, 2),
                                round(kg, 4), round(r.tac, 2), round(ukupno_kg, 4),
                            ])
                        obradeno += 1
                    except Exception as greska:
                        ws.append([put.name, f"GREŠKA: {greska}"])
                for stupac, sirina in zip("ABCDEFGHIJKL", (42, 16, 18, 14, 24, 11, 10, 13, 12, 14, 10, 20)):
                    ws.column_dimensions[stupac].width = sirina
                wb.save(cilj)
                self._red.put(("mapa_gotovo", cilj, obradeno))
            except Exception as greska:
                self._red.put(("greska", greska, traceback.format_exc()))

        threading.Thread(target=posao, daemon=True).start()


def main() -> None:
    app = Aplikacija()
    try:
        sep_modul.nadji_ghostscript()
    except GhostscriptNijeNaden as greska:
        messagebox.showerror("Ghostscript nije pronađen", str(greska))
    app.mainloop()


if __name__ == "__main__":
    main()
