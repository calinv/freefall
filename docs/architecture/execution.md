# Execuție și observații

[Arhitectură](README.md) · [Capabilități](capabilities.md) · [Verificare](verification.md)

Pentru fiecare pas alegem separat cum observăm ținta, cum acționăm și cum verificăm rezultatul. De exemplu, putem citi poziția unui buton prin accesibilitate, apăsa cu mouse-ul și verifica într-o observație ulterioară că elementul a devenit selectat.

| Strategie propusă | Regula de selecție |
| --- | --- |
| Visual | Capturi și input vizibil. Potrivită când trebuie exercitată interfața reală. |
| Semantic | Elemente accesibile sau DOM, când adaptorul le oferă. |
| Hybrid | Combină surse legate de aceeași țintă și observație. |
| Auto | Alege între operațiile permise, respectând metoda cerută explicit. |

## Reguli ale buclei

1. Confirmăm identitatea țintei, sursele disponibile și bugetul rămas.
2. Observăm starea inițială. Dacă obiectivul este deja satisfăcut, verificăm fără input suplimentar.
3. Propunem o singură acțiune. Verificăm intenția, permisiunile și observația de referință.
4. Executorul local revalidează ținta și trimite acțiunea autorizată. Înregistrăm costul în bugetul comun.
5. Așteptăm o observație mai nouă decât acțiunea. Dacă lipsește, oprim pasul fără a repeta inputul.
6. Verificăm rezultatul. Un răspuns incert după trimitere cere observare sau ajutor. O eroare de format înainte de trimitere poate fi reîncercată limitat.

[Starea cererii](../../src/freefall/tasks/execution.py) urmărește bugetul și observația în așteptare. [Regulile de input](../../src/freefall/server/interactive.py) restrâng cererile explicite, de exemplu mișcarea cursorului fără clic sau introducerea unei adrese autorizate. [Dispecerul](../../src/freefall/server/dispatch.py) aplică restricțiile și păstrează mecanismul de siguranță.

## Interpretarea unei cereri vizuale

Consola și clientul desktop păstrează formularea cererilor vizuale din browser. O scurtătură în sintaxa protocolului, precum `press ctrl+t`, poate trece direct la verificarea de siguranță. Pentru restul, Brain cere modelului selectat să clasifice textul separat de captură. Acceptă doar o structură JSON validă. Verifică dacă adresa și termenii de căutare provin din cerere. O clasificare greșită, dar validă, rămâne posibilă. Pe profilul Codex, clasificarea și confirmarea focusului consumă apeluri suplimentare.

## Clic cerut explicit

Pentru „Dă clic pe Minus”, obiectivul este livrarea unui singur clic. Modelul identifică un pas de clic în cererea originală și extrage ținta și numărul. Valoarea implicită este unu. Pentru două sau trei clicuri, Brain cere și fragmentul din instrucțiunea originală care exprimă numărul. Clasificarea rămâne o interpretare a modelului. Protocolul acceptă un gest de cel mult trei clicuri. Un gest consumă o acțiune.

Brain verifică numărul de clicuri și butonul mouse-ului înainte de trimitere. După confirmarea clientului și o captură proaspătă, marchează pasul cu sursa `acknowledgement`. Nu mai cere modelului o acțiune pentru acel pas. Acest rezultat confirmă trimiterea gestului. Identificarea vizuală a butonului poate fi greșită. Verificarea AT-SPI cerută explicit rămâne activă la final.

O cerere precum „Verifică dacă valoarea a ajuns la 1” are un obiectiv separat. Pentru pașii Hermes în care trebuie interpretat efectul unui clic, Brain prezintă modelului imaginea de dinainte și pe cea de după. O propunere identică blocată în același pas trece la verificare fără input. Dacă dovezile lipsesc, pasul poate rămâne neconfirmat. Terminalul afișează numărul pasului, cadrele folosite și verbul propus, fără textul introdus.

## Trecerea între pași

Într-un plan Hermes, modelul vede comenzile confirmate din pasul curent. Brain păstrează istoricul întregii cereri pentru verificările de siguranță. Dacă prima propunere repetă clicul de la pasul anterior, Brain blochează clicul și oferă la următoarea tură și o imagine mărită cu controalele din jur. Coordonatele se raportează la captura completă. După trei propuneri identice blocate, Brain raportează pasul la care nu a identificat ținta.

Cu Ollama local, când rămân cel puțin doi pași fără reguli de clic sau de scriere, Brain caută în cererea originală acțiuni inverse ale unui control cu două stări. Folosește perechile numai dacă numărul de acțiuni corespunde planului și nu există conflicte cu pașii deja clasificați. Interpretarea depinde de model.

Pentru o pereche recunoscută, Brain cere separat citirea pictogramei mărite înainte de clic, fără să dezvăluie acțiunea așteptată. Dacă pictograma oferă deja acțiunea inversă, pasul se încheie fără clic. Altfel, pentru o potrivire exactă, Brain trimite cel mult un clic și verifică pe un cadru nou dacă pictograma oferă acum acțiunea inversă. O pictogramă neclară ori o stare neconfirmată oprește cererea. Citirea pictogramei nu dovedește efectul în afara ecranului.

## Schimbare condiționată de starea vizibilă

O condiție poate privi doar unul dintre pașii unei cereri. Când Ollama clasifică o cerere nouă drept condiționată, Brain cere separat modelului să citeze în ordine acțiunile din textul original. Acest apel folosește doar text. Brain verifică dacă fragmentele apar în această ordine și fără suprapuneri. Dacă lista este invalidă, cererea se oprește înainte de primul clic. O cerere condiționată cu mai multe acțiuni urmează planificarea obișnuită, inclusiv prin Hermes când este activ. Planificatorul primește cererea completă, cu condiția inițială. Fragmentele nu devin comenzi.

În jurnal, `visual request · route=ConditionalAction` indică o cerere tratată ca o singură acțiune condiționată. Pentru o secvență cu Hermes, caută `visual request · route=Hermes` și `visual plan · steps=…`. Numărul de pași aparține planului propus de Hermes și poate diferi de numărul fragmentelor.

Două butoane diferite pot controla aceeași stare. Pentru o singură acțiune condiționată, Brain permite cel mult un clic stânga simplu sau o comandă de tastatură, indiferent de coordonate. Repetarea unei cereri deja executate păstrează această restricție pe durata prezenței sale în istoricul sesiunii.

Cu Qwen, Brain cere mai întâi modelului o comparație între acțiunea oferită de pictogramă și cea cerută. Această etapă consumă o tură și nu poate trimite comenzi. Dacă butonul oferă deja acțiunea inversă, Brain lasă starea intactă. O comparație ambiguă, contradictorie sau incompletă oprește cererea fără input. Furnizorii care emit exclusiv comenzi fac evaluarea inițială în turul de planificare.

Înainte de clic, cu Ollama local, același model primește separat un decupaj mărit din jurul punctului propus. Nu primește textul cererii și nici răspunsul anterior. Brain compară acțiunea identificată pe buton cu cea cerută și oprește cererea dacă diferă. O scurtătură fără țintă vizibilă nu trece de această verificare.

După input, Brain cere o imagine nouă și acceptă numai răspunsul final sau o întrebare. O imagine neschimbată în modul vizual sau două propuneri inutilizabile la verificare duc la un rezultat neconfirmat. O schimbare în altă parte a imaginii poate induce modelul în eroare. Limita de input rămâne valabilă chiar și atunci.

În aceeași sesiune, Brain compară până la 32 de cereri condiționale distincte prin amprente SHA-256. Ignoră majusculele, diacriticele, spațiile redundante și punctuația finală uzuală. Un nou clic pentru aceeași cerere necesită dovezi că zona de 32 × 32 de pixeli din jurul primului clic s-a schimbat după input și a revenit la aspectul inițial. Regula se aplică și când modelul alege alt buton. Pentru taste fără coordonate verificarea folosește întreaga imagine. Acest istoric păstrează doar amprente și metadate în memorie. Mutarea ferestrei, animațiile sau schimbarea monitorului pot duce la un refuz prudent. Reformulările diferite pot fi tratate ca cereri noi.

Pe Wayland, clientul marchează momentul preluării fiecărui cadru din PipeWire. După o acțiune vizuală care poate modifica aplicația, clientul ignoră cadrele primite înainte de terminarea inputului, inclusiv la următoarea cerere. O simplă deplasare a cursorului poate lăsa imaginea statică. Jurnalul din terminal arată vârsta cadrului și dacă este același eșantion ca la trimiterea anterioară. Timpul măsurat indică primirea în client, fără a garanta că aplicația a terminat redesenarea.

## Scriere într-un câmp numit

Pentru o cerere simplă precum „Scrie Ana în câmpul Prenume”, Brain verifică dacă bugetul permite cel puțin două acțiuni. Permite întâi un singur clic stânga. După confirmare și o captură nouă, modelul caută semnele de focus în câmpul indicat. Dacă îl recunoaște și îl vede gol, poate propune scrierea valorii exacte o singură dată. Regula blochează trimiterea formularului și finalizarea prematură. Dacă destinația este ambiguă sau câmpul conține deja text, modelul primește instrucțiunea să ceară ajutor.

În modul vizual, modelul interpretează conturul câmpului, cursorul și valoarea afișată. Brain nu poate demonstra identitatea câmpului doar din coordonatele clicului. Dacă imaginea rămâne identică după tastare, oprește cererea fără repetare. Când este activată [verificarea AT-SPI](verification.md), apariția textului este verificată separat la final.

Cu Ollama local, modelul extrage eticheta și valoarea din cererea originală și le asociază pasului corespunzător. Brain validează fiecare text extras. Înainte de orice comandă vizuală `type`, [verificarea focusului](../../src/freefall/server/observation.py) cere separat modelului vizual să confirme câmpul activ pe o captură nouă, chiar dacă nu s-a extras o etichetă. După clic, modelul vede un decupaj mărit în jurul punctului apăsat. După o scurtătură de focus sau încărcarea unei pagini cu un câmp de căutare activ automat, vede captura întreagă. Un clic dintr-un pas anterior al planului nu autorizează tastarea. Dacă modelul nu poate confirma focusul, Brain oprește cererea fără să trimită textul.
