# Probă pe desktopul KDE cu Firefox și Spotify

[Plan consolidat](ROADMAP.md) · [Review-uri](architecture/reviews.md)

## Pregătire

1. Dacă ai deja Freefall deschis, apasă **Stop** și închide clientul. Din rădăcina proiectului pornește `clients/linux/scripts/desktop.sh`. Clientul pornește Brain local la autorizare.
2. Alege **Qwen3-VL 8B**, **Debug**, șase acțiuni per cerere și un singur monitor. Alege **Freefall nativ** și lasă **Verifică text nou prin AT-SPI** dezactivată pentru prima probă. Pe al doilea monitor poți ține Freefall cu **Ține interfața vizibilă**.
3. Pe monitorul partajat deschide în Firefox, cu Ctrl+O, fișierul local [voice-demo.html](../clients/linux/scripts/voice-demo.html). Pagina are un contor inițializat la zero și un câmp gol. Așază și Spotify pe acest monitor. Evită datele sensibile, inclusiv notificările.
4. Selectează fereastra Firefox din Freefall. Confirmă cu `CONTROL`, apoi aprobă sursa și scurtătura de oprire în KDE. Inputul este global. Nu mișca mouse-ul și nu schimba focusul în timpul unei cereri. La nevoie, folosește scurtătura de oprire confirmată în KDE sau Esc de două ori pe X11.

## Comenzi separate în aceeași sesiune

Așteaptă încheierea fiecărei comenzi înainte de următoarea. Verifică rezultatul în aplicație și compară-l cu imaginea și coordonatele din **Debug**.

| Aplicație | Comandă | Rezultat așteptat |
| --- | --- | --- |
| Firefox | Mută cursorul în centrul butonului Plus fără clic. | Cursorul ajunge pe Plus. Contorul rămâne la 0. |
| Firefox | Apasă o singură dată pe Plus. | Un singur clic, contorul arată Valoare 1. |
| Firefox | Scrie Maria în câmpul Nume. | În istoric apare un clic în câmp înainte de scriere. Câmpul conține Maria o singură dată. Contorul rămâne la 1. |
| Firefox | Deschide un tab nou. | Apare exact un tab nou în aceeași fereastră. În **Urmărește**, verifică imaginea **După acțiune**. Selectează **Apasă taste** pentru a revedea pagina inițială. |
| Spotify | Mută cursorul în centrul butonului de redare sau pauză, fără clic. | Cursorul ajunge în interiorul butonului. Starea redării rămâne aceeași. |
| Spotify, în redare | Dacă se redă muzică, pune-o pe pauză. | Poziția piesei se oprește. Verifică în Debug că s-a executat o singură acțiune, chiar dacă sunt vizibile două butoane de pauză. |
| Spotify, în pauză | Dacă se redă muzică, pune-o pe pauză. | Niciun clic și nicio apăsare de tastă. Poziția piesei rămâne fixă. |

Pentru proba cu două butoane, repetă aceeași cerere în aceeași sesiune, inclusiv cu un punct în plus la final. Compară ambele pictograme în captura **După acțiune** și în prima captură a cererii următoare. În terminal, `visual source` arată vârsta cadrului PipeWire în milisecunde. `reused=true` indică același eșantion ca la trimiterea anterioară. Pe un ecran static este posibil să nu apară cadre noi. Dacă modelul propune o nouă apăsare fără ca primul buton să fi revenit la starea inițială, așteaptă-te la un rezultat neconfirmat fără clic.

Înaintea probelor Spotify selectează fereastra lui din lista Freefall, fără **Stop**. Partajarea trebuie să rămână activă. Poți folosi **Pas cu pas** pentru a verifica poziția înainte de clic. Dacă propunerea este greșită, refuz-o. Un refuz trebuie să permită o nouă comandă.

## Probe opționale

- **Schimbarea ferestrei.** Cu Spotify selectat și Firefox pe același monitor, cere „Arată-mi fereastra Firefox”. Verifică dacă Firefox apare în prim-plan și devine ținta din Freefall. În Istoric trebuie să apară schimbarea ferestrei fără clicuri. Cere apoi „Arată-mi Spotify” și verifică dacă ambele ferestre au rămas deschise. Dacă o cerere ambiguă menționează altă aplicație din listă, poți alege între aducerea ei în prim-plan și executarea în fereastra curentă. Poți și anula.
- **Protecția la închidere.** În Auto și Debug, clientul cere confirmare înainte de o apăsare a mouse-ului în colțurile de sus ale ferestrei sau o scurtătură de închidere precum Alt+F4. Dacă bara de titlu este desenată de KWin, ca la Kate, Dolphin sau Spotify, zona protejată este doar bara, pe 48 de pixeli logici de la fiecare margine. Meniurile de sub ea nu cer confirmare. Dacă aplicația își desenează singură butoanele, ca Firefox, zona rămâne de 48 × 40 de pixeli logici. Verifică acțiunea înainte de aprobare. Poziția butoanelor depinde de aplicație și temă.
- **Comparație cu Codex.** Apasă **Stop** înainte de prima autentificare și rulează `scripts/login-hermes-codex.sh` în terminal. După conectarea în browser, revino la pagina de test. Alege **Hermes Agent** și **Codex · ChatGPT**. Capturile și comanda ajung la OpenAI și consumă din abonament. Repetă proba cu clicuri cu număr fix de mai jos. Folosește aceeași rezoluție, aceeași limită de acțiuni și reîncarcă pagina înaintea fiecărei probe. Compară numele, contorul, pașii și durata cu rezultatele din **Freefall nativ**. Hermes 1.0.7 alege implicit `gpt-6-sol`. Modelul implicit din Codex CLI poate fi diferit.
- **Verificarea rezultatului.** Revino la pagina de test în Firefox, reîncarc-o și verifică să scrie Valoare 0. Fixează fereastra, bifează **Verifică text nou prin AT-SPI**, introdu `Valoare 1` și cere un singur clic pe Plus. Dacă verificarea a reușit, repetă cu aceeași așteptare. Textul este deja prezent, deci comanda trebuie să se oprească înaintea clicului. Dacă Firefox nu expune geometria pe Wayland, notează mesajul și continuă fără opțiune.
- **Hermes Agent.** După [instalare](../clients/README.md#hermes-agent), apasă **Stop**, alege **Hermes Agent** cu același Qwen 8B, reîncarcă pagina de test și autorizează noua sesiune. Cere „Apasă o dată pe butonul Plus, apoi scrie Luca în câmpul Nume”. În Debug verifică cele trei acțiuni executate în ordine. Trebuie să vezi un clic pe Plus, un clic în Nume și o singură scriere. Verifică în Firefox că valoarea este 1 și câmpul conține exact Luca. Verifică dacă vezi focusul în câmp înaintea scrierii. Reîncarcă formularul și repetă cu altă formulare în aceeași sesiune. Compară fiecare rezumat cu rezultatul real și notează orice clic repetat.
- **Clicuri cu număr fix.** Reîncarcă formularul pentru a porni de la zero și cere „Dă clic de două ori pe butonul Plus, pe urmă scrie Luca în câmpul Nume și pe urmă dă clic o dată pe butonul Minus”. Verifică în Debug un dublu clic, un clic în câmp, scrierea și un singur clic pe Minus. Contorul ar trebui să arate 1. Valoarea este un criteriu al acestei probe manuale.
- **Schimbarea piesei cu Hermes Agent.** Cu o listă care are o piesă următoare, cere „Dacă se redă muzică, pune-o pe pauză, apoi selectează piesa următoare și pornește redarea”. Notează titlul inițial. Verifică dacă s-a schimbat o singură dată și dacă poziția avansează la final. Repetă din pauză. Dacă aplicația pornește automat piesa următoare, ultimul pas trebuie să se încheie fără încă un clic.
- **Două monitoare.** Repetă prima probă cu cursorul pornind de pe ecranul nepartajat. Pentru a schimba monitorul partajat, oprește sesiunea, mută fereastra de test pe celălalt ecran și autorizează-l. Compară locul real cu punctul din Debug la fiecare scară de afișare.

## Diagnostic după o comandă

**Auto** este modul implicit. În **Istoric**, bifează **Jurnal comenzi** înainte de autorizare pentru a putea analiza ulterior o cerere în oricare dintre cele trei moduri. **Debug** îți permite să vezi pe loc capturile și traiectoria cursorului. Trecerea la Auto sau oprirea sesiunii șterge istoricul vizual din memorie.

Cu **Hermes Agent**, urmărește **Plan propus** în Istoric la prima acțiune. Compară fiecare **Scop** cu acțiunea executată sau blocată și cu ținta din imagine. Dacă modelul omite lista, vezi doar scopurile pe care le-a indicat. Poți selecta o acțiune dintr-o cerere anterioară pentru a revedea planul ei. Lista și scopurile sunt păstrate numai în memoria clientului, indiferent de opțiunea de jurnalizare. Ele pot conține detalii private.

Pentru ultima cerere vizuală rulează `python3 scripts/inspect-desktop-log.py` din rădăcina proiectului. Pentru o cerere anterioară adaugă `--task-id N`. Verifică dacă punctul propus în imagine corespunde țintei de pe desktop, dacă poziția măsurată a cursorului a ajuns acolo și dacă acțiunea a primit confirmare. Un pas blocat înainte de execuție nu are rezultat de la client. Compară cadrul folosit de agent cu ultimul trimis și cu cel acceptat după acțiune.

Fișierele rămân pe disc după Stop, de obicei în `~/.local/state/freefall/`. `commands.jsonl` poate conține textul comenzilor. `debug.jsonl` păstrează metadatele acțiunilor, fără imagini, audio, text tastat sau nume de taste. Dacă problema ține de conținutul imaginii, verifică previzualizarea înainte de Stop. Evită datele private în timpul probelor.

Toate sesiunile folosesc aceleași fișiere. La rotație, fiecare jurnal înlocuiește unica sa copie anterioară, cu extensia `.1`. Limitele sunt de 1 MiB pentru comenzi și 2 MiB pentru diagnostic, în total 6 MiB cu ambele copii.

La tastare, compară numărul de caractere propuse (`chars`) cu cel din acțiunea confirmată de client (`input_chars`). `literal_in_request` indică dacă textul propus apare exact în cerere. Verifică separat ce a rămas în câmp. Dacă scrierea în jurnalul tehnic se întrerupe, clientul reîncearcă la următorul eveniment și marchează numărul de înregistrări pierdute în `lost_before`.
