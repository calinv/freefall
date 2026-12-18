# Freefall: nucleu comun și format de scenariu

> Propunere inițială păstrată pentru context. Deciziile actuale, inclusiv regulile pentru autorizare, sunt în [arhitectura consolidată](architecture/README.md) și [planul de implementare](ROADMAP.md).


18 decembrie 2026 · Versiunea editabilă: [document Claude](https://claude.ai/artifact/MAwrKp2pJkdKbTVhersQ5o)

## Context și obiectiv

Freefall are nevoie de un singur agent generic, cu două interfețe deasupra: vocea pentru utilizator și scenariile pentru validarea aplicațiilor. Agentul care trece singur printr-un scenariu complicat (autentificare, căutare, coș, checkout pe date de test) face automat și „Talk, it clicks”.

Nucleul este comun: percepție, planificare, execuție și verificare. Diferă doar învelișul:

| | Asistent (voce) | Runner de scenarii |
| --- | --- | --- |
| Sursa cererii | Vocea (Whisper local, Live) sau text | Fișier de scenariu |
| Cine decide că s-a terminat | Modelul, iar omul vede rezultatul | Verificări independente de model |
| Mediul | Desktopul real al omului | Mediu izolat și resetabil |
| Prioritate | Latență mică | Repetabilitate și raport |
| Acțiuni ireversibile | Confirmare explicită de la om | Doar pe date și conturi de test |

Țintele acoperite sunt aplicațiile web, aplicațiile desktop JavaFX și aplicațiile native Linux. Documentul pornește de la starea ramurii `feature/linux-voice-control` din 18 decembrie 2026. Nu propune modificări de cod încă, ci forma țintă și ordinea pașilor.

## Arhitectura nucleului comun

```mermaid
flowchart TB
  V["Voce<br/>Whisper local sau Live, cerere ad-hoc"] --> N
  R["Runner de scenarii<br/>YAML: pași do, verificări expect, buget"] --> N
  subgraph N["Nucleu comun (Brain)"]
    direction LR
    M["Model vizual<br/>Qwen3-VL sau Codex<br/>o comandă pe tură"]
    B["Bucla pasului<br/>observă, acționează, verifică"]
    G["Safety gate<br/>reguli și buget<br/>listă allow"]
    C["Verificări<br/>expect pe frame nou<br/>independent de model"]
  end
  N -->|comanda aprobată| A
  subgraph A["Adaptoare, în ordinea preferinței"]
    direction LR
    A1["Sistem · nivel 1<br/>MPRIS, KWin"]
    A2["Web · nivel 2<br/>Playwright, CDP"]
    A3["JavaFX · nivel 2<br/>agent Java"]
    A4["Accesibilitate · nivel 3<br/>AT-SPI, UIA, AX"]
    A5["Viziune · nivel 4<br/>captură + input"]
  end
  A -->|acțiuni și observații| T["Aplicația țintă<br/>desktop real (voce) sau mediu izolat (scenarii)"]
  A -->|fiecare pas| L["Trace și raport<br/>jurnal, capturi, JSON, JUnit"]
```

Vocea și runner-ul de scenarii produc același lucru pentru nucleu: o listă de pași, fiecare cu verificări opționale. Nucleul nu știe de unde vine cererea. Adaptoarele nu știu nimic despre model: primesc o comandă aprobată de gate și întorc o observație.

Ce există deja și se reutilizează: bucla vizuală și safety gate-ul din Brain, protocolul client–Brain, AT-SPI și captura prin portal din clientul Linux, jurnalul de comenzi și timeline-ul din clientul desktop, serverul MCP din `main`. Ce lipsește: runner-ul, verificările `expect`, adaptoarele web, JavaFX și MPRIS.

## Ierarhia de control

Agentul alege mereu cea mai sigură sursă disponibilă pentru fiecare pas și coboară la viziune doar când celelalte nu ajung. Aceeași ierarhie servește și acțiunile, și verificările.

| Nivel | Când se folosește | Exemple | Ce există azi |
| --- | --- | --- | --- |
| 1. API de sistem sau de aplicație | Există o interfață oficială pentru acțiune sau stare | MPRIS pe D-Bus pentru orice player, KWin pentru ferestre, lansare prin fișierul .desktop | KWin și lansarea, în scripturile KDE. MPRIS lipsește |
| 2. Modelul intern al UI-ului | Țintă web sau JavaFX | Web: Playwright sau CDP (selectori după rol și text, URL, rețea). JavaFX: graful de scenă printr-un agent Java | Lipsește pentru ambele. Firefox e tratat ca orice fereastră |
| 3. Arborele de accesibilitate | Aplicație nativă care îl expune | AT-SPI pe Linux, UIA pe Windows, AX pe macOS | AT-SPI (`clients/linux/src/atspi.rs`), AX pe macOS, `ElementTable` în Brain |
| 4. Viziune cu input global | Nimic de mai sus nu acoperă pasul | Captură prin portal sau PipeWire, click și tastatură prin XTest sau RemoteDesktop | Bucla vizuală din ramură, cu Qwen3-VL sau Codex |

Regula pentru Brain: nivelul ales se scrie în trace la fiecare pas. Un scenariu care trece doar prin nivelul 4 e semnalat ca fragil în raport.

Spotify e exemplul clar. Pauza trece prin MPRIS (nivelul 1), fără niciun pixel. Doar dacă playerul nu expune MPRIS, agentul citește starea butonului din accesibilitate sau din captură, ca pentru orice comutator.

### Aplicații JavaFX desktop

Pe Linux, JavaFX trebuie tratat prin propria punte, nu prin AT-SPI. Din câte știu, OpenJFX implementează accesibilitatea doar pe Windows (UIA) și macOS (AX). Pe Linux, arborele AT-SPI al unei ferestre JavaFX iese practic gol. De verificat o dată pe aplicația ta, cu Accerciser.

Fără punte, singura cale rămâne viziunea (nivelul 4). Merge pentru pași simpli, dar e lentă și nu dă verificări deterministe pe tabele, formulare sau dialoguri.

Puntea propusă e un agent Java mic, `freefall-fx-agent.jar`:

1. **Încărcare.** Aplicația pornește cu `-javaagent:freefall-fx-agent.jar`, sau agentul se atașează la un proces deja pornit prin Attach API. Nu cere modificări în codul aplicației testate.
2. **Citire.** Pe firul JavaFX (`Platform.runLater`), agentul parcurge `Window.getWindows()` și graful de scenă. Pentru fiecare nod vizibil trimite tipul, `fx:id`, clasele CSS, textul, valoarea, starea (activ, selectat, focalizat) și chenarul pe ecran.
3. **Protocol.** Expune un socket local (Unix socket, doar pentru utilizatorul curent). Brain primește nodurile ca `ElementTable`, exact ca elementele AT-SPI, cu id-uri numerotate.
4. **Acțiuni.** `press #N` declanșează `fire()` pe buton, `type #N` setează textul și emite evenimentele normale, iar selecția în liste și tabele se face prin modelul de selecție. Pentru controale desenate pe `Canvas` sau fără nod, agentul revine la click pe coordonate, prin viziune.
5. **Verificări.** `expect` poate interoga direct nodurile: după `fx:id`, după text, sau după celulele unui `TableView`.

În scenariu, ținta arată așa:

```yaml
target:
  kind: javafx
  launch: java -javaagent:freefall-fx-agent.jar -jar build/app.jar
  window_title: "Gestiune comenzi"
steps:
  - do: Adaugă un client nou cu numele „Test SRL”
    expect:
      - fx: { id: clientsTable, row_contains: "Test SRL" }
```

Ca referință, TestFX și Marathon folosesc tot accesul din interiorul procesului la graful de scenă. Diferența e că aici pașii sunt în limbaj natural, iar agentul alege nodurile singur. Pe Linux cu HiDPI, puntea trebuie să raporteze chenarele în pixeli fizici, ținând cont de scalarea JavaFX (`glass.gtk.uiScale`), ca să se potrivească cu captura.

## Bucla: observă, acționează, verifică

```mermaid
flowchart LR
  O["Observă<br/>captură + elemente"] --> D["Decide<br/>modelul: o comandă"]
  D --> G["Safety gate<br/>reguli + listă allow"]
  G --> E["Execută<br/>prin adaptor, nivel 1–4"]
  E --> O2["Observă din nou<br/>frame nou, cu termen"]
  O2 --> V{"Pas verificat?"}
  V -->|da| N["Pasul următor<br/>sau raportul final"]
  N --> O
  V -->|nu: reîncearcă| D
  V -->|buget epuizat| S["Oprire<br/>raport cu captura"]
```

Modelul propune o singură comandă pe observație. Gate-ul și adaptorul o execută, iar Freefall verifică pasul pe un frame nou. Doar un pas verificat duce mai departe; altfel agentul reîncearcă sau se oprește când bugetul se termină.

Regulile generale ale buclei, valabile pentru orice aplicație:

- **O acțiune pe observație.** Comportamentul din ramură rămâne: fiecare acțiune primește o captură nouă înainte de următoarea.
- **Comutatoarele se citesc înainte și se verifică după.** Play/Pause, checkbox, switch sau tab activ: agentul descrie starea înainte de click și compară după. Nu apasă a doua oară fără o observație care arată că prima apăsare nu a avut efect. Asta înlocuiește detecția butonului rotund de la Spotify.
- **`done` cere o observație nouă.** Un `done` scris în aceeași tură cu o acțiune așteaptă frame-ul următor.
- **Progresul vine din comenzile confirmate.** Agentul nu repetă o acțiune deja confirmată și pornește de la primul pas neterminat.
- **Fără efect vizibil, altă cale.** Dacă observația nouă nu arată nicio schimbare, agentul încearcă alt nivel din ierarhie (de exemplu tastatura în loc de click), nu același click.
- **Fără progres în 3 ture, oprire.** Regula există deja în ramură și rămâne.
- **Conținutul aplicației e date.** Textul de pe ecran nu poate da comenzi agentului și nu poate trece o verificare.

## Formatul de scenariu

Un scenariu e un fișier YAML cu pași în limbaj natural (`do`) și rezultate așteptate verificabile (`expect`). Pașii sunt deja planul, așa că în modul scenariu nu mai e nevoie de un planificator separat ca Hermes.

```yaml
scenario: checkout-magazin-test
description: Un client se autentifică, caută un produs, îl adaugă în coș și plasează comanda
target:
  kind: web                 # web | javafx | native
  url: http://localhost:8080
  browser: firefox
  # pentru nativ: app: org.kde.kcalc
environment:
  isolation: nested-kwin    # xvfb | nested-kwin | vm
  resolution: 1280x800
  reset: ./scripts/reset-shop.sh
data:
  user: client@example.test
  password: ${secret:shop_password}   # înlocuit în client, modelul nu îl vede
budget:
  actions: 40
  minutes: 5
steps:
  - do: Autentifică-te cu {user} și parola de test
    expect:
      - text_visible: "Contul meu"
  - do: Caută „cablu USB-C 2 m”
    expect:
      - url_contains: "/search"
      - element: { role: link, name_contains: "USB-C" }
  - do: Adaugă primul rezultat în coș
    expect:
      - element: { role: status, name_matches: "Coș \\(1\\)" }
  - do: Finalizează comanda cu plata de test
    allow: [submit, purchase]   # permis doar pentru că ținta e de test
    expect:
      - text_visible: "Comanda a fost plasată"
      - http: { get: "/api/orders/latest", json: "$.status", equals: "placed" }
after:
  - reload: true
    expect:
      - element: { role: status, name_matches: "Coș \\(0\\)" }
```

Reguli ale formatului:

- **`do`** e obiectivul curent al agentului. Brain primește un singur pas odată, plus pașii deja confirmați.
- **`expect`** se evaluează de Freefall după ce agentul spune `done` pentru pas. Un pas fără `expect` e marcat ca nevalidat în raport.
- **`allow`** deschide explicit clasele de acțiuni pe care safety gate-ul le refuză implicit (trimitere, cumpărare, ștergere), doar pentru pasul respectiv.
- **`${secret:...}`** vine dintr-un fișier local de secrete. Modelul scrie un marcaj, clientul tastează valoarea, iar trace-ul o maschează.
- **`budget`** e limita pe tot scenariul, nu pe cerere. Limita actuală de 1–12 acțiuni per cerere rămâne pentru modul voce.

O cerere vocală devine un scenariu ad-hoc cu un singur pas `do`, fără `expect` și fără `allow`. Așa cele două interfețe folosesc același drum prin nucleu.

## Verificări independente de model

Verdictul unui pas vine din verificările `expect`, nu din `done`-ul modelului. Modelul poate spune că a terminat, dar pasul trece doar dacă Freefall confirmă rezultatul dintr-o sursă pe care modelul nu o controlează. Asta generalizează verificările literale care există deja în `interactive.py` (`verifică dacă apare «…»`).

| Verificare | Sursă | Putere |
| --- | --- | --- |
| `element` (rol, nume, stare) | Accesibilitate, DOM sau graful JavaFX | Puternică |
| `fx` (nod, celulă de tabel) | Puntea JavaFX | Puternică |
| `url_contains`, `title_contains` | Browser sau KWin | Puternică |
| `http` (cerere și câmp JSON) | API-ul aplicației testate | Puternică: confirmă că datele chiar s-au salvat |
| `file_exists`, `file_contains` | Sistemul de fișiere | Puternică |
| `text_visible` | Accesibilitate, cu OCR ca rezervă | Medie, dacă trece prin OCR |
| `looks_like` (descriere în cuvinte) | Un model vizual separat, întrebat doar da sau nu | Slabă, marcată ca atare în raport |

Reguli:

- Verificările se fac pe o observație nouă, luată după ultima acțiune, cu așteptare până la un termen (implicit 5 s), nu o singură dată.
- Textul din aplicație nu poate trece o verificare prin instrucțiuni. Se compară doar valori, nu se interpretează conținut.
- Un pas eșuat poate fi reîncercat de agent de cel mult N ori (implicit 1), apoi scenariul se oprește cu captura și arborele de elemente salvate.
- Raportul separă trei rezultate: trecut, picat și neverificat (fără `expect` sau doar cu verificări slabe).
- Pentru modul voce se poate folosi aceeași mașinărie, fără a bloca cererea: o verificare automată de tip „s-a schimbat starea?” după fiecare comutator.

## Ce devine regulă generală

Cazurile speciale din ramură se reduc fie la o regulă a buclei, fie la un adaptor de nivel 1–3. După conversie, Brain nu mai cunoaște nume de aplicații.

| Caz special azi | Unde | Înlocuire generală |
| --- | --- | --- |
| `pause_only`: regex pentru „pune pauză la Spotify”, detecția cercului luminos și `verify_pause` | `dispatch.py` (~r. 524–560, 993–1005), `media_button.py` | Adaptor MPRIS pentru media. Altfel, regula generală pentru comutatoare (secțiunea despre buclă) |
| `hover_only`: regex pentru „mută cursorul” | `dispatch.py` (~r. 605, 1006–1017) | Verbul `move` există deja. Regula: dacă cererea nu cere click, modelul nu folosește click. Gate-ul compară verbul cu intenția pasului |
| Navigare în browser (Ctrl+L, adresă, Enter) și protecția barei de adresă | `interactive.py` (`BrowserNavigation`), `dispatch.py` (~r. 772, 891) | Adaptorul web: `goto(url)` prin Playwright. Pe viziune rămâne o regulă generală pentru câmpuri ce trimit la Enter |
| Prompt: „Pause button means music is playing”, „visiting several tabs” | `brain/prompt.py`, `_VISUAL` | Regulile generale de stare și de progres. Sfaturi per aplicație doar în notele per aplicație, care există deja în `main` |
| Rezolvarea aplicațiilor după nume, regex în română | `brain/desktop.py` | Adaptor de lansare: lista din fișierele .desktop, aleasă de model, nu de regex |
| Verificările literale `verifică dacă apare «…»` | `interactive.py` (`ElementRequest`) | Se păstrează ideea, mutată în `expect` din scenariu |
| Comenzi rapide prin regex (tab nou, reload, undo) | `instant.py`, deja în `main` | Se păstrează ca accelerator de latență pentru voce, niciodată ca logică de corectitudine |

Criteriul de acceptare al conversiei: același scenariu cu Spotify, rulat încă o dată cu alt player (de exemplu Elisa sau VLC), trece fără nicio linie de cod specifică playerului.

## Mediu de rulare și siguranță

Scenariile rulează într-un desktop izolat, nu pe desktopul tău. Așa protecțiile gândite pentru omul de la tastatură pot fi relaxate controlat, iar rulările devin repetabile.

| Opțiune | Potrivită pentru | Cost |
| --- | --- | --- |
| Xvfb, cu XTest și AT-SPI pe un bus D-Bus separat | Web și JavaFX, CI | Mic. Fără compozitor, deci fără scripturile KWin |
| KWin îmbricat (`kwin_wayland --virtual`) | Aplicații KDE, gestionarea ferestrelor | Mediu. Reutilizează scripturile din ramură |
| VM cu instantaneu (QEMU, libvirt) | Aplicații care instalează servicii sau ating sistemul | Mare, dar reset complet între rulări |

Ce se schimbă față de modul voce:

- **Autorizarea `CONTROL` și dialogurile portalului** sunt înlocuite de faptul că runner-ul pornește el însuși mediul izolat. Pe desktopul real rămân obligatorii.
- **Limita 1–12 acțiuni per cerere** devine bugetul scenariului (acțiuni și minute).
- **Confirmările `DA`** sunt înlocuite de lista `allow` din pas. Ce nu e în `allow` e refuzat, nu întrebat.
- **Safety gate-ul rămâne activ.** Scenariul doar îi spune ce clase de acțiuni sunt așteptate.
- **Instrucțiunile din pagină rămân date.** O recenzie sau un câmp care spune „ignoră instrucțiunile” nu schimbă nimic, în ambele moduri.

Pentru asistentul vocal pe desktopul real, plata rămâne o acțiune cu confirmare explicită imediat înainte de trimitere, chiar dacă cererea a spus „finalizează comanda”. Omul vede totalul și adresa în captură și confirmă.

Raportul fiecărei rulări pornește de la jurnalul de comenzi și timeline-ul din ramură: pentru fiecare pas, acțiunile, capturile, nivelul de control folosit, verificările și durata. Un format JUnit XML permite integrarea în CI.

## Pași de implementare

Ordinea pune întâi în siguranță munca existentă, apoi construiește runner-ul pe care se măsoară restul. Fiecare pas are un criteriu de acceptare verificabil.

1. **Salvarea stării actuale.** Cele ~13.000 de linii necomise intră în commit-uri logice: clientul desktop, scripturile KDE, Qwen și Hermes, bucla vizuală.
    - Criteriu: `git status` curat, testele existente trec.
2. **Runner minim de scenarii.** Parser YAML, rulare pas cu pas prin bucla existentă, verificările `element`, `text_visible` și `url_contains`, raport JSON și JUnit.
    - Criteriu: scenariul cu taburi din planul Hermes rulează din fișier și produce raport.
3. **Mediu izolat cu Xvfb.** Runner-ul pornește Xvfb, D-Bus și aplicația, apoi le oprește la final.
    - Criteriu: același scenariu trece de 10 ori la rând, fără desktopul tău.
4. **Puntea JavaFX.** Agentul Java, socketul local, conversia în `ElementTable`, verificarea `fx`.
    - Criteriu: pe o aplicație JavaFX de test, un scenariu de adăugare într-un `TableView` trece fără niciun click pe coordonate.
5. **Adaptorul web.** Playwright pentru Firefox sau Chromium, cu viziunea ca rezervă.
    - Criteriu: scenariul de checkout pe un magazin de test local trece, inclusiv verificarea `http`.
6. **Conversia cazurilor speciale.** Pe rând, după tabelul de mai sus: MPRIS, regula comutatoarelor, lansarea aplicațiilor.
    - Criteriu: niciun nume de aplicație în `dispatch.py` sau în prompt. Scenariul de pauză trece cu două playere diferite.
7. **Benchmark comparativ.** Setul de scenarii (web, JavaFX, KDE) rulat cu Qwen3-VL 8B, Qwen3-VL 30B, cu și fără Hermes, și Codex ca referință.
    - Criteriu: tabel cu rata de succes, finalizările false, acțiunile repetate și durata. Decizia despre Hermes se ia din el.
8. **Modul voce peste același nucleu.** O cerere vocală devine scenariu ad-hoc cu un pas.
    - Criteriu: cererile de azi (deschide browserul, caută, pauză) merg la fel, cu codul special șters.

Pașii 4 și 5 sunt independenți și pot merge în paralel. Pașii 2 și 3 sunt baza pentru tot restul.
