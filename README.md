# Pokrivnost

Mjerenje pokrivenosti bojom na etiketi, po separacijama: CMYK i Pantone (spot) boje.

## Pokretanje

Dvoklik na `Pokrivnost.bat`, ili iz konzole:

```
python pokrivnost.py
```

## Kako radi

1. Program rasterizira PDF preko Ghostscripta, uređajem `tiffsep`, koji za
   svaku separaciju izbaci zasebnu 8-bitnu ploču. Zato se Pantone boje mjere kao
   prave separacije, a ne kao pretvorba u RGB.
2. Sam pronalazi etikete po vektorskoj putanji stanc noža (separacija `CUT`,
   `DIE`, `STANCA`...). Maska je točan oblik etikete, pa zaobljene i nepravilne
   etikete (kolerete) rade jednako dobro kao kvadratne, pa nema potrebe za
   pretvaranjem u pravokutnik.
3. Za označenu etiketu računa, unutar njezinog oblika:
   - **Pokrivenost %**: tonski ponderirano, koliko boje stvarno ide na tu
     površinu. To je broj za potrošnju boje.
   - **S bojom %**: koliki dio površine uopće ima te boje, bez obzira na ton.
   - **Maks. %**: najjači ton te boje na etiketi.
   - **TAC**: zbroj svih uključenih boja.
   - **Najveći zbroj u jednoj točki**: maksimalni nanos na najgoroj točki.

## Označavanje etikete

- **Klik** na etiketu: odabire ju (obris je već pronađen automatski).
- **Povlačenje mišem**: ručno označi područje. Program prvo pokuša unutar
  označenog naći pravu stanc konturu; ako je nema, mjeri označeni pravokutnik.

## Separacije u zbroju

Tehničke separacije (`CUT`, `SUBSTRAT`, biganje, kote...) prepoznaju se po
nazivu i po defaultu **ne ulaze** u zbroj. Klik na kvačicu u tablici uključuje
ili isključuje bilo koju separaciju. Npr. ako `WHITE` u konkretnom poslu nije
tiskana bijela nego tehnička maska, isključi ju.

## Potrošnja boje (kg / 1000 araka)

Boja pada samo na etikete, ne na prazan prostor između njih, pa se potrošnja
računa iz **broja etiketa na arku** i površine jedne etikete (koju program točno
mjeri iz stanc oblika):

    Potrošnja po boji = broj etiketa × Pokriv. % × površina etikete (m²) × konstanta
    Ukupna potrošnja  = zbroj svih uključenih boja

Unosi:

- **Broj etiketa/arku**: koliko etiketa stane na jedan tiskovni arak. Glavni broj
  za izračun. Upiši ga iz svoje montaže, ili klikni **≈ iz arka** za grubu
  procjenu.
- **Konstanta**: kg boje na 1000 araka pri 100% pokrivenosti i 1 m². Default 1.0.

Stupac "kg/1000" u tablici i redak "Ukupna potrošnja" preračunavaju se čim
promijeniš neki unos.

### Procjena broja etiketa iz arka

Ako ne znaš broj napamet, u pod-okviru "Procjena broja etiketa iz arka" upiši
dimenziju arka i napust (lijevo/desno/gore/dolje, oduzima se sa svake strane), pa
klikni **≈ iz arka**. Program grubo procijeni koliko etiketa stane u mrežu
(proba obje orijentacije). To je samo procjena; ispravi broj ako montaža nije
pravilna mreža.

### Kalibracija konstante

Konstantu namjesti na poznatom poslu: ako znaš stvarnu potrošnju nekog posla,
podesi konstantu da ti program pogodi taj broj, pa ostane točna i za ostale.
Konstanta je zapravo gramaža nanosa boje (g/m² pri punom tonu).

## Način traženja etiketa

| Način | Kada |
|---|---|
| `auto` | Uobičajeno. Redom pokuša vektor → raster → grafika. |
| `vektor` | Iz vektorske putanje stanc noža. Najtočnije. |
| `stanca` | Rasterski, iz stanc separacije. Za spljoštene PDF-ove bez vektora. |
| `grafika` | Iz opsega otisnute grafike, kad stance uopće nema. Uključuje napust, pa je nešto veća od stvarne etikete. |

## Rezolucija

300 dpi je dobar kompromis. 600 dpi je točniji na finim rasterima i sitnom
tekstu, ali troši oko četiri puta više memorije (A4 s deset separacija ≈ 350 MB).

## Obrada cijele mape

Gumb `Obradi cijelu mapu…` prođe kroz sve PDF-ove u mapi, uzme najveću
pronađenu etiketu na prvoj stranici i složi zbirni Excel izvještaj.

## Preduvjeti

Python paketi:

```
pip install pymupdf numpy pillow scipy openpyxl
```

Ghostscript je raspakiran u:

```
C:\Users\Tehnolog\AppData\Local\Programs\Ghostscript\bin\gswin64c.exe
```

Program ga sam nađe na toj putanji, u `C:\Program Files\gs`, ili preko `PATH`.
Ako ga držiš drugdje, postavi varijablu okoline `POKRIVNOST_GS` na punu putanju
do `gswin64c.exe`.
