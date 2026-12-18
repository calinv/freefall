# Freefall · Plan de implementare pentru scenarii web și aplicații native

**Stadiu** — propunere de implementare pe ramura locală `feature/scenario-runner`, pornită din `main` la `67d3757`. Comenzile `freefall scenario` și formatul de mai jos descriu interfața propusă.

## Ce trebuie să putem demonstra

1. **Web, prima livrare.** Un tester rulează un fișier pe Firefox, vede rezultatul fiecărui pas și poate reproduce o eroare fără microfon, Ollama sau acces la internet.
2. **Web, scenariu complet.** Același tester rulează autentificare, navigare și deconectare pe o aplicație de test. Poate genera o primă versiune a scenariului dintr-o descriere în română, apoi o poate inspecta, salva și rula repetat.
3. **Linux nativ.** Același motor controlează o aplicație selectată, de exemplu un calculator. Poate verifica rezultatul prin interfața de accesibilitate. Pentru Spotify, o integrare separată poate controla redarea și verifica piesa curentă.

**Decizie de proiectare.** Modelul propune pași. Executorul rezolvă țintele și verifică starea aplicației după acțiune. Un răspuns `ok=true` la click confirmă comanda. Testul trece numai dacă observația ulterioară corespunde rezultatului așteptat.

## Prima demonstrație în Firefox

Pornim de la pagina locală cu Plus, Minus și Nume folosită în prototipul vocal. O includem ca fixture independentă de `.scratch` în prima livrare web. Exemplul următor trebuie să poată fi salvat ca `scenarios/web/counter.yaml`.

```yaml
version: 1
name: Contor și formular
target:
  kind: web
  browser: firefox
  fixture: counter
steps:
  - expect: {by: {role: status}, text: "Valoare 0"}
  - click: {by: {role: button, name: Plus}}
  - expect: {by: {role: status}, text: "Valoare 1"}
  - click: {by: {role: button, name: Minus}}
  - expect: {by: {role: status}, text: "Valoare 0"}
  - fill: {by: {role: textbox, name: Nume}, value: Maria}
  - expect: {by: {role: textbox, name: Nume}, value: Maria}
```

```bash
freefall scenario validate scenarios/web/counter.yaml
freefall scenario run scenarios/web/counter.yaml
freefall scenario run scenarios/web/counter.yaml --live --headed
```

Prima comandă validează fișierul. A doua afișează planul fără să pornească browserul și raportează `PLANNED`. A treia deschide un context Firefox izolat, execută pașii și închide doar resursele create de scenariu. Pentru demonstrația negativă schimbăm valoarea așteptată la pasul 3 din 1 în 2. Raportul trebuie să indice pasul 3, valoarea observată 1 și pașii rămași neexecutați.

## Componente și limite

| Componentă propusă | Responsabilitate |
|---|---|
| [CLI](src/freefall/cli.py) și `src/freefall/scenarios/schema.py` | Comenzi, citire YAML sigură, validare strictă Pydantic, versiune și erori cu numărul pasului. |
| `scenarios/runner.py` | Parcurgere în ordine, limite de timp, verificări de siguranță, întrerupere, rezultate și eliberarea resurselor. |
| `scenarios/adapters/web.py` | Playwright pentru Python, sesiune de browser separată per test, identificare prin rol și nume accesibil, citirea stării din DOM. |
| `scenarios/adapters/linux.py` | Legătură cu clientul Rust, captură privată, elemente AT-SPI și rezultate de execuție structurate. |
| `scenarios/report.py` | Un rezultat comun pentru terminal, JSON, JUnit și ulterior HTML. |
| `scenarios/planner.py` | Generează scenarii candidate din text prin [providerii existenți](src/freefall/providers). Folosește aceeași validare ca fișierele scrise manual. |

Contractul comun acoperă deschiderea sesiunii, operațiile disponibile, rezolvarea unei ținte, citirea stării, acțiunea și închiderea. Fiecare adaptor declară ce poate face înainte de primul pas. De exemplu, `fill` înseamnă înlocuirea valorii. Dacă aplicația nativă permite doar inserare, cerem explicit `insert` sau raportăm operația ca nesuportată. Identificatorii DOM și AT-SPI rămân în adaptor.

Păstrăm compatibilitatea cu [rutinele existente](src/freefall/tasks/routines.py). Acestea au restricții proprii de înregistrare și redare. Nu le extindem implicit cu parole, URL-uri sau comenzi arbitrare.

## Ordinea implementării

Fiecare etapă poate fi revizuită separat. **PR 1 și PR 2 alcătuiesc prima versiune utilizabilă.** După PR 2, explorarea aplicațiilor native poate continua independent de autentificare și de modelul AI.

| Etapă | Livrabil | Criteriu de acceptare |
|---|---|---|
| **PR 1 · Contract și execuție simulată** | Schema v1, CLI, adaptor în memorie, comenzi `click`, `fill`, `expect`, rezultat JSON. | Fișierele cu versiuni necunoscute, chei duplicate, pași necunoscuți sau ținte incompatibile sunt respinse înainte de orice efect. Testele acoperă oprirea și expirarea timpului. |
| **PR 2 · Firefox local** | Fixture, adaptor Playwright, rulare vizibilă și headless, test pozitiv și test negativ. Dependențe opționale cu versiuni exacte în [pyproject.toml](pyproject.toml). | 10 rulări consecutive pornesc de la 0, trec toate verificările și nu lasă procese proprii active. O țintă duplicată blochează clickul. Varianta negativă eșuează la pasul 3. |
| **PR 3 · Rapoarte și CI** | JUnit XML, rezumat HTML local, capturi opționale la eșec, job Linux separat pentru testul de browser. | O aserțiune greșită face jobul să eșueze. Raportul indică pasul și diferența, iar datele sensibile de test lipsesc din artefacte. |
| **PR 4 · Autentificare și scenarii web** | Aplicație de test locală cu login, sesiune, coș și logout. Referințe la credențiale de test, configurare externă a mediului permis. | Sunt verificate login valid, respingerea unei parole invalide, totalul coșului și imposibilitatea accesării paginii protejate după logout. O redirecționare în afara destinațiilor permise este oprită. |
| **PR 5 · Instrucțiuni în română** | `freefall scenario plan` generează un fișier inspectabil. Folosim un provider simulat în teste și Ollama local pentru demonstrație. | „Apasă Plus și verifică valoarea 1” produce un plan valid. Reluarea fișierului funcționează cu modelul oprit. O cerere ambiguă solicită clarificare înainte de execuție. |
| **PR 6 · Linux nativ** | Adaptor pentru o aplicație deja pornită, cu o sesiune persistentă și operații prin AT-SPI. | Apasă o singură dată butonul din [aplicația GTK](clients/linux/fixtures/gtk_fixture.py) și citește contorul. Un al doilea proces identic rămâne neatins. Repetă pe KCalc dacă expune controalele și rezultatul. |
| **PR 7 · Lansare și multimedia** | Registru local de aplicații aprobate, lansare cu argumente fixe, integrare MPRIS pentru redare, pauză și stare. | Lansarea repetată reutilizează instanța selectată. Pe Spotify autentificat se verifică redarea. Selectarea listei favorite se testează separat prin interfața accesibilă sau un API autorizat. Dacă lista nu poate fi identificată, se raportează explicit limita. |

## Reguli de execuție

- **Ținte.** Exact o potrivire vizibilă și disponibilă pentru fiecare acțiune. Dacă lipsește, așteptăm până la limita pasului. Dacă sunt mai multe, oprim pasul și raportăm ambiguitatea. Rezolvăm din nou elementele după schimbarea paginii.
- **Reîncercări.** Repetăm doar citirile și verificările. Dacă rezultatul unui click este incert, verificăm efectul înainte de a decide cum încheiem testul. Nu retrimitem automat acțiunea. O aserțiune eșuată oprește scenariul.
- **Rezultate.** Cod de ieșire propus `0` pentru succes sau plan valid, `1` pentru test eșuat, `2` pentru configurație, operație nesuportată sau blocaj de siguranță, `130` pentru întrerupere. Raportul separă `PLANNED`, `PASSED`, `FAILED`, `BLOCKED` și `CANCELLED`. Un plan simulat nu produce un test JUnit trecut.
- **Siguranță.** Păstrăm [regulile proiectului](CONTRIBUTING.md) și [politica de siguranță](SECURITY.md). Înainte de orice acțiune aplicăm [SafetyGate](src/freefall/safety/gate.py) și verificăm oprirea. Integrăm acțiunile web în traseul de execuție validat din [Executor](src/freefall/act/executor.py). Orice acțiune care cere confirmare rămâne blocată în lipsa răspunsului. CI rulează offline, pe date sintetice, fără desktopul utilizatorului.
- **Secrete.** Folosim doar referințe la variabile aprobate, de exemplu `secret_ref: TEST_PASSWORD`. Valoarea se rezolvă local la execuție și se introduce doar în câmpul și originea aprobate. Nu ajunge în solicitările AI, pașii serializați, loguri sau capturi. Dezactivăm capturile și trasările pe paginile sensibile. MFA rămâne un pas manual. Pentru CI putem testa separat starea autentificată printr-o sesiune sintetică a fixture-ului.
- **Izolare.** Scenariul nu poate executa shell, JavaScript arbitrar sau alege singur ce domenii sunt permise. Prima versiune rulează doar fixture-uri locale. Contextul browserului nu reutilizează profilul utilizatorului. Datele din pagină nu pot extinde permisiunile planului.
- **Linux.** Păstrăm verificarea PID-ului și a momentului pornirii procesului, legarea privată a ferestrei și oprirea de urgență. Verificăm separat X11 în Xvfb și Wayland cu selecție manuală. Clientul transmite date structurate prin [protocolul Freefall](protocol/README.md). Dacă lipsesc informații, actualizăm schema și testele de compatibilitate înaintea adaptorului. Nu activăm automat controlul global al mouse-ului.

## Ce rămâne de decis după prima demonstrație

- Prima aplicație web proprie, mediul de staging, originile acceptate și contul de test.
- Prioritatea între extinderea la Chromium, testarea unei aplicații native concrete și generarea de scenarii în română.
- Cerințele de păstrare a rapoartelor și integrarea în sistemul CI folosit de proiectul testat.

**Primul pas de implementare** este un test al contractului din exemplu cu un adaptor în memorie. Testul verifică ordinea acțiunilor, refuzul unei ținte ambigue, oprirea la pasul 3 și absența oricărei acțiuni în modul implicit. Aplicația reală și datele de autentificare pot fi alese după ce acest flux funcționează.
