# Review după fiecare două componente

[Plan consolidat](../ROADMAP.md) · [Arhitectură](README.md)

Înainte de următoarea pereche revizuim împreună comportamentul celor două componente. Verificăm ce se întâmplă la succes, refuz, întrerupere și pierderea țintei. Căutăm regresii în fluxul vizual implicit, probleme de compatibilitate și date private care ar putea ajunge în protocol sau jurnal. Înregistrăm corecțiile, testele și ce necesită încă o probă manuală.

> Recenziile istorice care menționează planificarea sau revizuirea pașilor prin Hermes descriu prototipul retras. Rezultatele respective nu evaluează [Hermes Agent](planning.md).

## Probe pe KDE real · 22 decembrie 2026

Am rulat câte o dată cele trei probe rămase deschise, în modul Debug, cu Qwen3-VL 8B local. Am comparat jurnalul cu rezultatul observat de utilizator în aplicații.

| Probă | Jurnal | Rezultat observat |
| --- | --- | --- |
| Comutare Firefox și Spotify | `visual.resolve` a întors `focus` pentru ambele cereri, fără task vizual | Comutarea a funcționat. |
| Firefox cu Plus, Luca și Minus, prin Hermes Agent | Dublu clic, clic în câmp, scriere și un clic, în 22,4 s | Contorul arată 1, câmpul conține Luca. |
| Spotify cu pauză, piesa următoare și redare, prin Hermes Agent | Două clicuri în 17,1 s, fără propuneri blocate | Titlul s-a schimbat o singură dată. Redarea a pornit singură. |

- **Focus.** În Firefox, modelul a propus scrierea imediat după dublul clic. Brain a blocat-o, iar modelul a selectat câmpul la tura următoare.
- **Ollama oprit.** O primă încercare în Firefox s-a încheiat cu `timeout` după 121 s, fără acțiuni executate, deoarece serverul Ollama nu rula. Comutarea ferestrelor a funcționat și fără el. Clientul ar trebui să semnaleze lipsa serverului la autorizare.
- **Limite.** O singură rulare nu măsoară fiabilitatea. Jurnalul nu arată motorul selectat la comutarea ferestrelor. Rămâne repetarea cu Freefall nativ.

## Condiția ignorată de Hermes Agent și verificarea butonului

La proba Spotify pornită din pauză, agentul a apăsat Play, apoi Next, și a raportat succes. Jurnalul arată aceeași secvență ca la proba pornită din redare. Reușita anterioară nu dovedea deci că modelul citise starea.

Am reprodus eroarea pe un player sintetic. La clicul greșit, modelul 30B a declarat scopul „Pause the music if playing”, iar citirea separată a pictogramei a dat `play`. Am adăugat [verificarea butonului](planning.md#verificarea-butonului-înainte-de-clic). Am rulat aceleași 12 cazuri, cu trei formulări, două stări inițiale și cu sau fără redare automată, pe codul vechi și pe cel nou.

| Model | Înainte | După |
| --- | ---: | ---: |
| Qwen3-VL 8B | 0/12 | 7/12 |
| Qwen3-VL 30B | 5/12 | 7/12 |

- **Limite.** Rezultatele sunt pe imagini sintetice, cu o singură rulare per caz. Eșecurile rămase includ pași săriți, ordine greșită și ținte imprecise. 8B confundă pictograma pentru piesa următoare cu `play`.
- **Spotify real, din pauză, cu 30B.** Brain a blocat apăsarea butonului Play, apoi agentul a apăsat o singură dată Next. Cererea s-a încheiat `unverified`. Cauza exactă nu era în jurnal. Acum motivul unui ultim apel respins intern apare în mesaj și în `commands.jsonl`.

## Compararea modelelor cu același Hermes Agent

Am rulat aceleași 12 cazuri sintetice cu alte modele, ca să separăm limitele modelului de cele ale harness-ului.

| Model | Rezultat | Durată per cerere |
| --- | ---: | ---: |
| Qwen3-VL 8B | 7/12 | 4–10 s |
| Qwen3-VL 30B | 7/12 | 3–12 s |
| Qwen3.8 27B, fără raționament | 9/12, apoi 8/12 | 8–15 s |
| Qwen3.8 27B, raționament scurt | 11/12, apoi 11/12 | 7–18 s |
| Codex, fără verificarea butonului | 12/12 | 11–22 s |

- **Scara coordonatelor.** Prima serie Qwen3.8 a dat 0/12, deși alegea butoanele corecte. Modelul răspundea în pixeli, pentru că mesajul conținea dimensiunea imaginii. Pentru el trimitem acum scara de la 0 la 1000.
- **Eșecul rămas** la Qwen3.8 este același în ambele serii, un clic într-o zonă goală, prea sus față de buton.
- **Limite.** Un singur tip de aplicație, pe imagini sintetice de 960 × 540. Codex nu a fost încercat pe Spotify real.

## Qwen3.8 27B pe Spotify real · 22 decembrie 2026

Am repetat pe KDE cererea cu pauză, piesa următoare și redare, prin Hermes Agent. Primele trei încercări s-au oprit din cauze care nu țineau de alegerile modelului.

| Oprire | Cauză | Corecție |
| --- | --- | --- |
| `missing_mapping` la primul clic | Clientul păstra coordonatele a 16 cadre, circa 20 s. Primul răspuns a durat 21 s. | Păstrează 256 de cadre, circa 5 minute. |
| Eroare după primul clic | Cererea avea 8252 de tokeni, peste contextul Ollama de 8192. Imaginile sintetice mici ascundeau problema. | Ollama pornește cu `OLLAMA_CONTEXT_LENGTH=16384`. |
| `stale` la al treilea clic | Spotify a pornit singur piesa următoare cât timp modelul alegea Play. Protecția a blocat corect clicul, dar oprea toată cererea. | Agentul primește ecranul nou cu starea `changed` și decide din nou. După trei schimbări la rând, cererea se oprește. |

După corecții, trei din trei probe au reușit, confirmate de utilizator.

| Pornire | Clicuri | Durată |
| --- | --- | ---: |
| Din redare | Pauză, Next | 39,8 s |
| Din pauză | Next | 18,2 s |
| Din pauză | Next | 17,6 s |

- **Decizie.** Qwen3.8 27B este modelul implicit pentru Hermes Agent. Am eliminat Qwen3-VL 30B, mai slab în comparație și cu un consum mai mare de memorie. Freefall nativ păstrează Qwen3-VL 8B.
- **Limite.** Sunt trei rulări pe o singură aplicație. Starea `changed` a fost exersată doar în teste și în simulare, unde au reușit două din două cazuri.

## Schimbarea ferestrei și protecția comenzilor de închidere

Am urmărit cererea „arata-mi fereastra firefox” din jurnal. Rezolvarea locală a întors `continue`. Modelul a trimis un clic la (1898, 15) în captura de 1920 × 1080 și a repetat propunerea de trei ori. Doar primul clic a fost executat.

Am verificat schimbarea în ambele direcții cu două ferestre simulate, inclusiv reordonarea listei după activare. Clientul păstrează selecția până la confirmarea activării de către sistem. O altă probă reproduce punctul global (3946,5, 15,5) și verifică cererea de confirmare în toate cele trei moduri. Protecția geometrică poate cere confirmare și pentru alte comenzi din colțuri sau poate omite un buton de închidere amplasat în altă parte. Comutarea a trecut ulterior [proba pe KDE real](#probe-pe-kde-real--22-decembrie-2026). Protecția la închidere nu a fost verificată acolo.

## Selecția modelului și conversația Hermes prin Codex

Am verificat că profilul local pornește implicit și rămâne local la eroare. Selecția explicită Codex cu Hermes cere autentificare separată înainte de partajare. În proba offline am folosit Hermes 1.0.7 cu un profil temporar, autentificare simulată și răspunsuri HTTP simulate. Am verificat captura inițială, un apel al instrumentului Freefall, captura următoare și răspunsul final. Profilul izolat poate porni fără informații despre suportul vizual al modelului. Adaptorul trimite imaginile direct modelului selectat și dezactivează acțiunile paralele. Rămâne [proba pe desktop cu abonamentul real](../test-desktop-kde.md#probe-opționale).

## Tastarea prin Hermes și jurnalul de diagnostic

Am verificat că agentul poate transmite separat textul și poziția cursorului. Testele acoperă blocarea coordonatelor adăugate la text, păstrarea numerelor cerute explicit, numărarea caracterelor, rotația fișierelor și reluarea jurnalizării după o eroare. Jurnalul original era incomplet, deci nu putem stabili unde s-a dat ultimul clic din acea sesiune.

În două rulări cu Firefox pe un ecran X11 izolat și Hermes cu Qwen3-VL 8B, am verificat rezultatul prin titlul paginii de test. După două clicuri pe Plus, completarea câmpului Nume și un clic pe Minus, pagina a raportat valoarea 1 și numele Luca.

## Planul Hermes și istoricul din clientul Linux

Am verificat transmiterea planului și a scopului prin același flux de diagnostic folosit pentru coordonate. Testele acoperă alegerea cererii, o încercare blocată, limita de repetări, ștergerea la Stop și excluderea descrierilor din jurnalul tehnic. Planul rămâne separat de comenzile pe care clientul le poate executa.

În probele cu pictograme și Qwen3-VL 8B, impunerea listei la fiecare apel a provocat repetarea ultimei ținte. Am păstrat lista opțională și afișăm scopul fiecărei încercări când lista lipsește. Au trecut cele două variante cu un singur buton de redare. În proba separată cu două butoane sincronizate, modelul a enumerat corect pașii, dar a interpretat greșit starea inițială și a sărit primul pas. Nu am validat Spotify pe desktopul real.

## Capturile din Brain și deciziile Hermes după o acțiune

Am reprodus retrimiterea aceleiași imagini după blocarea unui clic repetat. Brain oferă acum cea mai recentă captură disponibilă și păstrează separat imaginea folosită pentru verificarea focusului. Am verificat că o repetare blocată nu consumă buget și că simpla actualizare a capturii nu permite tastarea într-un câmp schimbat.

Au trecut 178 de teste de regresie și șase probe Hermes cu Qwen3-VL 8B local. În interfețele simulate cu un singur control de pornire și pauză, modelul a executat două clicuri la reluare automată și trei când reluarea cerea intervenție. Probele suplimentare cu două controale sincronizate au arătat că modelul poate sări primul pas sau anunța succesul prea devreme. Rămâne necesară verificarea în aplicația reală.

## Trasabilitatea acțiunilor în Brain și în clientul Linux

Am verificat cum se leagă propunerea din Brain de poziția cursorului, rezultatul execuției și prima observație acceptată după acțiune. Ultimul cadru trimis de client la primirea propunerii poate fi mai nou decât cel folosit pentru decizie. Diferența singură nu dovedește că agentul a folosit o imagine depășită.

Am simulat un clic urmat de o repetare blocată în Auto, Debug și Pas cu pas. Am verificat și jurnalizarea dezactivată, filtrarea datelor private și rotația fișierelor. Jurnalul tehnic exclude capturile și textul tastat. Jurnalul de comenzi poate păstra cererea utilizatorului.

Au trecut 1.266 de teste Python, 164 de teste Rust, Ruff, Clippy și compilarea Linux cu PipeWire. Rămân [proba pe desktopul KDE](../test-desktop-kde.md) și compilarea pe macOS.

## Selecția motorului și execuția prin Hermes Agent

Am verificat împreună selectorul desktop și traseul comenzilor până la client. Freefall nativ pornește independent. Hermes Agent păstrează o conversație pe durata cererii și refolosește procesul între cereri. Erorile de comunicare opresc cererea fără reluarea acțiunii sau schimbarea automată a motorului.

Prima probă a scos la iveală o captură inițială veche. Acum agentul primește cea mai recentă imagine disponibilă. După input verificăm secvența și timpul de captură. Înainte de tastare verificăm și dacă s-a schimbat zona câmpului. Testele acoperă refuzul, anularea, răspunsurile întârziate de la cererea anterioară și finalizarea după o acțiune blocată.

Au trecut 1.259 de teste Python, 158 de teste Rust și trei probe cu Qwen3-VL 8B local pe capturi sintetice. În modul nativ au fost selectate trei taburi în ordine. În Hermes Agent am verificat două comenzi în aceeași sesiune și o cerere în care al doilea buton apare după primul clic. Compilarea cu PipeWire, Clippy și Ruff au trecut. Rămân [proba pe desktopul KDE](../test-desktop-kde.md) și compilarea pe macOS.

## Etapele 1 și 2 · Starea cererii și adaptorul de ferestre

Am revizuit împreună bugetul cererii și permisiunile adaptorului. Brain păstrează consumul între pași, iar clientul reverifică fereastra și punctul de input înainte de execuție. Testele acoperă pierderea controlului, selecția fără activare, o operație indisponibilă și lipsa unei observații după input. Scurtăturile directe mai au o cale separată de execuție, iar originea cererii nu este încă unificată între toate modurile.

## Etapele 3 și 4 · Controlul vizual și verificarea locală AT-SPI

- **Suprapunere.** Verificarea unui punct folosea filtrul ferestrelor eligibile pentru selecție. Un panou sau o notificare putea acoperi punctul. Am separat cele două filtre și am adăugat probe cu ferestre suprapuse, meniuri și indicii pasive.
- **Monitoare decalate.** Dreptunghiul comun includea spațiul dintre ecrane. Clientul cere acum ca centrul ferestrei și punctele verificate pentru input sau pentru AT-SPI să fie pe un monitor partajat. Reconfirmă configurația înainte de verificarea țintei, inclusiv după deplasarea cursorului.
- **Dovezi.** Citirea inițială incompletă, schimbarea procesului și lipsa unei capturi proaspete opresc confirmarea. Am identificat o limită între componente. Brain putea finaliza planul înaintea rezultatului local. Următoarea pereche mută verificarea înainte de finalizare.
- **Probe.** Teste KWin simulate, client Rust, verificare GTK și clicuri reale în Xvfb. Rămân de măsurat pe Wayland geometria raportată de fiecare aplicație și efectul suprafețelor cu regiuni de input personalizate.

## Integrarea etapelor 4 și 5 · Rezultatul în Brain și revizuirea planului Hermes

- **Finalizare prematură.** Brain putea scrie succes în telemetrie înainte de răspunsul local. Verificarea se încheie acum sub aceeași blocare a execuției, înainte de înregistrarea verdictului și înainte de finalizarea ultimului pas.
- **Cadre și întreruperi.** O secvență mai mare putea indica o captură veche. Cerem un timp de captură ulterior cadrului de referință și inputului. Clientul reverifică termenul și preluarea controlului după citirea AT-SPI. Răspunsurile expirate, duplicate sau cu un identificator greșit nu pot confirma pasul.
- **Repetări.** După revizuire, Brain blochează și reluarea exactă a primei acțiuni dintr-un pas care a trimis mai multe comenzi. Anularea în timpul planificării păstrează bugetul consumat. O verificare nereușită nu pornește replanificarea. Rămâne posibil ca modelul să propună o acțiune echivalentă la alte coordonate.
- **Probe.** 554 teste Python și 226 teste Rust trecute, cinci verificări GTK și proba de integrare în Xvfb, șase probe Hermes cu Qwen 8B local. Cinci folosesc imagini sintetice, iar una verifică doar revizuirea obiectivelor rămase. Compilarea desktop Linux, Clippy și Ruff au trecut. Rămân [probele manuale pe KDE](../test-desktop-kde.md) și compilarea nativă pe macOS.

## Prima probă în Firefox · mutare fără clic

Clientul a confirmat mutarea și a trimis un cadru nou. Brain a mai cerut trei decizii, toate blocate de restricția de input. Cererea simplă de mutare se încheie acum după confirmarea clientului și o captură proaspătă, chiar când cursorul nu apare în imagine. Aceasta confirmă deplasarea raportată de client. Identificarea butonului de către model trebuie în continuare verificată separat.

Testele acoperă o mutare refuzată, lipsa unui cadru nou, o întrebare suplimentară și următorul clic într-o cerere separată. Qwen 8B a ales un punct din interiorul butonului Plus într-o probă cu două butoane sintetice și imagine identică înainte și după mutare.

## A doua probă în Firefox · imaginea după o scurtătură

Clientul a afișat pagina inițială după apăsarea tastelor. O comandă directă putea termina execuția înainte de următoarea captură. În plus, istoricul păstra vizibil cadrul folosit pentru alegerea acțiunii. Am revizuit împreună capturarea rezultatului și afișarea în istoric.

În Debug și Pas cu pas, clientul reutilizează o captură de după ultimul input. Dacă lipsește ori a sosit prea repede, așteaptă până la 250 ms de la confirmarea inputului, verifică din nou fereastra și cere o singură captură înainte de a readuce Freefall în prim-plan. O cerere cu verificare AT-SPI folosește cadrul verificării. Modul Auto rămâne neschimbat.

Testele simulează Ctrl+T, afișarea noului cadru și revenirea la cel inițial. Am verificat și selecția manuală, expirarea cadrelor, refuzul și trecerea la altă cerere. Aplicațiile lente pot afișa o stare intermediară. Rămâne de verificat pe KDE ce imagine livrează PipeWire după deschiderea unui tab.

## Firefox și Spotify · focusul câmpului și comutatoarele cu mai multe butoane

Am revizuit împreună cele două [reguli de execuție](execution.md). Scrierea într-un câmp numit are nevoie de două acțiuni separate de o observație. Schimbarea condiționată a unei stări permite cel mult una. În proba Spotify, două clicuri la coordonate diferite au trecut de filtrul de duplicate. Al doilea a anulat efectul primului. Acum Brain limitează întreaga cerere inclusiv când modelul schimbă butonul sau propune o tastă.

În prima probă cu un player simulat aflat deja în pauză, Qwen 8B a propus uneori un clic. Am separat citirea pictogramelor de alegerea acțiunii. Am verificat din nou ambele stări inițiale, inclusiv cazul cu două butoane care reflectă aceeași stare. Pentru furnizorii care emit doar comenzi, am testat cu un model simulat că limita se păstrează și fără citirea separată.

Au trecut 595 de teste automate și nouă probe cu Qwen 8B local. Rămân de verificat pe [desktopul KDE](../test-desktop-kde.md) recunoașterea pictogramelor reale și focusul indicat de Firefox. O schimbare vizibilă în altă zonă poate induce în eroare verificarea vizuală.

## Verificarea între cereri și prospețimea capturii Wayland

La repetarea aceleiași cereri în pauză, modelul a raportat pe rând `same` și `opposite` în două probe. În prima a apăsat celălalt buton. Numărul cadrului identifica trimiterea, iar jurnalul vechi nu arăta dacă PipeWire furnizase un eșantion nou. Am revizuit împreună confirmarea vizuală și sursa cadrelor.

- **Brain.** Simularea unei clasificări greșite a reprodus al doilea clic chiar și când se schimbase doar punctuația. Acum Brain verifică zona primului clic înainte de a permite repetarea. Cu Ollama local verifică și pictograma mărită înainte de input. Un refuz explicit în modul Pas cu pas permite o nouă încercare.
- **Client.** Un eșantion dinaintea clicului nu mai poate servi drept cadru de după clic. Testul Rust acoperă trecerea la următoarea cerere și acceptarea unui eșantion nou cu pixeli identici.
- **Probe.** Au trecut 606 teste Python, 223 de teste Rust și două probe cu Qwen 8B pe un player simulat. Într-una, butonul secundar a rămas intenționat în starea veche la repetarea cererii. A rămas un singur clic executat. Validarea pe Spotify real cu această versiune rămâne deschisă.

## Hermes în Firefox · recuperarea răspunsului și focusul câmpului

La proba cu Plus și Nume, jurnalul a confirmat un clic, o captură nouă și două răspunsuri Qwen respinse în aceeași tură. Textul original era mascat. Nu cunoaștem forma exactă a răspunsului invalid. Pe un formular sintetic am descoperit separat că modelul putea propune scrierea imediat după clicul pe Plus.

- **Recuperare.** Dacă Brain nu a transmis nicio comandă din tura afectată, cere o singură dată o comandă în text simplu. Verifică răspunsul complet înainte să trimită ceva clientului. Păstrează etapa și bugetul rămas. Testul introduce un răspuns invalid după clicul pe Plus și verifică revenirea la instrumentul Qwen în tura următoare.
- **Focus.** La un pas care identifică un câmp recunoscut în cererea originală, Brain numără separat acțiunile din pas. Un clic anterior pe alt control nu autorizează scrierea. O propunere cu altă valoare este blocată. Detectarea depinde de formularea cererii și de recunoașterea etichetei în plan. Identitatea vizuală a câmpului rămâne o apreciere a modelului.
- **Probe.** Au trecut 639 de teste Python, 29 de teste ale clientului desktop și 10 probe locale cu Qwen 8B, inclusiv formularul sintetic cu Hermes. Rămâne proba manuală pe Firefox în KDE.

## Interpretarea cererilor vizuale și durata serverului Hermes

- Am verificat traseul de la client la Brain. Consola și interfața grafică rescriau cereri despre taburi înainte de clasificare. Acum păstrează textul original. O comandă de tastare între ghilimele trece prin aceeași verificare de focus ca o comandă fără ghilimele. Gestionarea locală a ferestrelor și aserțiunile din modul privat au în continuare o sintaxă proprie.
- În proba inițială, Qwen 8B a clasificat diferit aceeași condiție cu și fără punct final. Am clarificat instrucțiunile, am fixat temperatura clasificării locale la zero și am păstrat restricția pentru cererile condiționale deja executate în aceeași sesiune. Interpretarea primei cereri și a focusului poate fi încă greșită.
- Am verificat că două planuri succesive folosesc același proces Hermes. Un proces separat de test Brain a pornit un singur server înainte de prima comandă. La închiderea sesiunii, procesul și directorul temporar au dispărut. Testele acoperă și întreruperea unei cereri, recuperarea la cererea următoare și izolarea sesiunilor.
- Într-un experiment separat, Hermes a primit o imagine sintetică și textul într-un singur apel la Qwen 8B. Pe două variante ale formularului a citit ambele contoare și a propus puncte în interiorul butonului Plus mutat între probe. Aplicația păstrează deocamdată planificarea textuală și analiza vizuală separată în Brain.
- Au trecut 761 de teste Python, 29 de teste Rust pentru clientul desktop și 19 probe cu modelul local Qwen 8B. Verificarea manuală pe [desktopul KDE](../test-desktop-kde.md) rămâne separată.

## Numărul de clicuri și verificarea rezultatului

În sesiunea Firefox, clientul a confirmat un singur clic pe Minus. Brain a primit cadre noi și a raportat trei propuneri blocate. Jurnalul vechi nu păstra răspunsurile exacte. Pe un formular sintetic am simulat primele șapte ture, apoi Qwen 8B a propus același clic de trei ori. Instrucțiunea de clic rămăsese activă după confirmare. Nu avem dovezi că modelul urmărea valoarea zero.

Am revizuit împreună numărarea clicurilor și [criteriul de încheiere a pasului](execution.md). Pentru un clic explicit recunoscut, Brain verifică numărul înainte de trimitere și încheie pasul după confirmare și o captură nouă, inclusiv când pixelii sunt identici. Pentru un rezultat cerut separat, verificarea rămâne necesară. Confirmarea clientului dovedește trimiterea gestului. Alegerea țintei depinde în continuare de model.

Au trecut 798 de teste Python și 24 de probe locale cu Qwen 8B. În proba completă cu Hermes, agentul a executat în cinci ture vizuale două clicuri pe Plus, focalizarea câmpului Nume, scrierea textului Luca și un clic pe Minus. Formularul simulat a rămas la 1. Proba pe Firefox în KDE rămâne separată.

## Controale apropiate și acțiuni inverse în același plan

În sesiunea Spotify, Brain a executat un clic la primul pas. La pasul al doilea a blocat două propuneri identice cu acel clic, apoi a intrat în verificare fără să fi executat vreo acțiune pentru pasul curent. Jurnalul nu arată cum a interpretat modelul pictogramele. Am verificat împreună istoricul fiecărui pas și identificarea controalelor cu două stări.

- Pe un player sintetic, Qwen 8B și 30B au interpretat pictograma izolată pentru piesa următoare ca redare. Pe grupul mărit de trei pictograme, 8B a identificat schimbarea piesei. 30B a descris derularea înainte și înapoi. Aceste observații depind de imaginile și întrebările folosite.
- Pentru același scenariu, Codex a propus clicuri la (480, 485), (550, 485) și (480, 485). Simulatorul a reluat proba de la primul clic după corectarea citirii butonului implicit al mouse-ului. Planul a rămas fix. Codex a recunoscut schimbarea titlului și a pictogramelor de redare.
- Testele simulate verifică blocarea unui clic din pasul anterior, folosirea imaginii mărite, oprirea când starea este neclară și evitarea unei acțiuni deja realizate. Proba locală cu Hermes include pornirea din pauză și redarea automată la schimbarea piesei. Verificarea manuală pe [desktopul KDE](../test-desktop-kde.md) rămâne separată.

## Condiții într-o cerere cu mai mulți pași

În două sesiuni consecutive, cererea de pauză, schimbare a piesei și reluare a redării s-a oprit la primul cadru cu `condition review unknown`. Qwen 8B a reprodus clasificarea întregii cereri ca o singură acțiune condiționată. Brain nu a pornit planificarea în acele două încercări.

Am revizuit împreună alegerea traseului și interpretarea pașilor. O primă modificare a clasificării a afectat o cerere de completare a formularului în care utilizatorul descria al doilea pas înaintea primului. Am păstrat clasificarea inițială și am limitat verificarea suplimentară la cererile condiționate cu Ollama. Testele resping fragmente inventate, suprapuse sau în ordine inversă și verifică primirea cererii originale de către Hermes. Dacă modelul copiază un pas întreg în locul etichetei unui buton, Brain îi prezintă separat cererea originală și pașii pentru o singură corectare înainte de execuție.
