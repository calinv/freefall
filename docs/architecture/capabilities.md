# Capabilități și portabilitate

[Arhitectură](README.md) · [Execuție](execution.md) · [Siguranță](security.md)

## Ce există în repository

| Platformă | Bază de reutilizat | Ce rămâne de verificat sau construit |
| --- | --- | --- |
| Linux cu KDE Plasma 6 | [Client Rust](../../clients/linux/src/), [desktop](../../clients/desktop/src/) și [integrare KWin](../../clients/linux/scripts/workspace.py) | Separarea enumerării monitoarelor, ferestrelor și spațiilor de lucru de interfața KDE |
| Alte distribuții Linux cu KDE | Aceleași componente dacă sunt disponibile dependențele | Instalare, versiuni, permisiuni, captură și input pe configurația țintă |
| GNOME, alte medii Wayland sau X11 | [Portal](../../clients/linux/src/portal.rs), [X11](../../clients/linux/src/x11.rs), [AT-SPI](../../clients/linux/src/atspi.rs) | Probe de capabilități, selecția țintei, oprire, focus și integrarea specifică mediului |
| macOS | [Client Swift](../../app/Sources/FreefallClient/) cu captură, AX și input | Negocierea noilor funcții, prezentarea progresului și verificări pe Mac |
| Windows | [Client Rust](../../clients/windows/src/), [UI Automation](../../clients/windows/src/uia.rs) și [backenduri Windows](../../clients/windows/src/win/) | Integrarea modurilor noi și verificări pe Windows |

Interfața grafică nouă este [compilată pentru Linux](../../clients/desktop/src/main.rs), iar fluxul curent de control vizual din [sesiunea Brain](../../src/freefall/server/session.py) cere Linux. Tabelul descrie codul disponibil, fără a garanta paritatea între platforme.

## Contractul pentru un adaptor nou

1. Reutilizează operațiile existente de captură, accesibilitate și input. Pentru Rust, punctul de plecare este [backend.rs](../../clients/core/src/backend.rs). Swift implementează contractul prin protocol.
2. Declară separat operațiile de citire și cele care modifică starea. De exemplu, accesul la lista de ferestre nu implică dreptul de a le activa.
3. Verifică disponibilitatea în sesiunea curentă și limitează rezultatul la permisiunile acordate. Recalculează la schimbarea țintei, retragerea permisiunilor sau pierderea conexiunii.
4. Leagă fiecare observație de țintă și de sistemul său de coordonate. Testează conversia pentru două monitoare cu scalări diferite, origini negative și mutarea ferestrei.
5. Raportează explicit operațiile indisponibile. Dacă nu se poate garanta ținta sau oprirea de urgență, controlul activ rămâne blocat. O metodă alternativă poate fi aleasă numai în limitele autorizate.

## Evoluția protocolului

Păstrăm câmpul `platform` pentru convenții precum tastele și regulile platformei. Trimitem platforma explicit în `session.create`. În prezent [detecția implicită din Brain](../../src/freefall/platforms.py) distinge doar Windows de macOS. Pentru Linux nu ne bazăm pe această valoare implicită.

Extindem negocierea existentă de capabilități din [schema v1](../../protocol/freefall-protocol.v1.json). O funcție nouă se folosește doar când ambele capete o acceptă. Un client vechi trebuie să poată continua sesiunea de bază fără evenimente necunoscute. Orice extindere pe fir are exemple valide și invalide și teste pentru Python, Rust și Swift.

## Criteriu de portare

Un port declară exact combinațiile testate de sistem, sesiune grafică și funcții. Testele comune folosesc adaptoare simulate. Pe sistemul real verificăm cel puțin permisiunea refuzată, alegerea și pierderea țintei, o acțiune observabilă, oprirea în timpul execuției și eliberarea inputului. Funcțiile absente apar ca indisponibile în interfață.
