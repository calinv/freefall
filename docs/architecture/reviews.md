# Review după fiecare două componente

[Plan consolidat](../ROADMAP.md) · [Arhitectură](README.md)

Înainte de următoarea pereche revizuim împreună comportamentul celor două componente. Verificăm ce se întâmplă la succes, refuz, întrerupere și pierderea țintei. Căutăm regresii în fluxul vizual implicit, probleme de compatibilitate și date private care ar putea ajunge în protocol sau jurnal. Înregistrăm corecțiile, testele și ce necesită încă o probă manuală.

## Adaptorul de ferestre și verificarea locală AT-SPI

- **Suprapunere.** Verificarea unui punct folosea filtrul ferestrelor eligibile pentru selecție. Un panou sau o notificare putea acoperi punctul. Am separat cele două filtre și am adăugat probe cu ferestre suprapuse, meniuri și indicii pasive.
- **Monitoare decalate.** Dreptunghiul comun includea spațiul dintre ecrane. Clientul cere acum ca centrul ferestrei și punctele verificate pentru input sau pentru AT-SPI să fie pe un monitor partajat. Reconfirmă configurația înainte de verificarea țintei, inclusiv după deplasarea cursorului.
- **Dovezi.** Citirea inițială incompletă, schimbarea procesului și lipsa unei capturi proaspete opresc confirmarea. Am identificat o limită între componente. Brain putea finaliza planul înaintea rezultatului local. Următoarea pereche mută verificarea înainte de finalizare.
- **Probe.** Teste KWin simulate, client Rust, verificare GTK și clicuri reale în Xvfb. Rămân de măsurat pe Wayland geometria raportată de fiecare aplicație și efectul suprafețelor cu regiuni de input personalizate.
