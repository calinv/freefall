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

## Schimbare condiționată de starea vizibilă

Două butoane diferite pot controla aceeași stare. Pentru cererile vizuale simple care încep cu „Dacă”, „Doar dacă”, „If” sau „Only if”, Brain permite cel mult un clic stânga simplu sau o comandă de tastatură, indiferent de coordonate. Secvențele explicite marcate cu „apoi”, „pe urmă”, „and then” sau expresii echivalente recunoscute rămân la planificatorul obișnuit. Limita se aplică unei singure cereri.

Cu Qwen, Brain cere mai întâi modelului o comparație între acțiunea oferită de pictogramă și cea cerută. Această etapă consumă o tură și nu poate trimite comenzi. Dacă butonul oferă deja acțiunea inversă, Brain lasă starea intactă. O comparație ambiguă, contradictorie sau incompletă oprește cererea fără input. Furnizorii care emit exclusiv comenzi fac evaluarea inițială în turul de planificare.

Înainte de clic, cu Ollama local, același model primește separat un decupaj mărit din jurul punctului propus. Nu primește textul cererii și nici răspunsul anterior. Brain compară acțiunea identificată pe buton cu cea cerută și oprește cererea dacă diferă. O scurtătură fără țintă vizibilă nu trece de această verificare.

După input, Brain cere o imagine nouă și acceptă numai răspunsul final sau o întrebare. O imagine neschimbată în modul vizual sau două propuneri inutilizabile la verificare duc la un rezultat neconfirmat. O schimbare în altă parte a imaginii poate induce modelul în eroare. Limita de input rămâne valabilă chiar și atunci.

În aceeași sesiune, Brain compară până la 32 de cereri condiționale distincte prin amprente SHA-256. Ignoră majusculele, diacriticele, spațiile redundante și punctuația finală uzuală. Un nou clic pentru aceeași cerere necesită dovezi că zona de 32 × 32 de pixeli din jurul primului clic s-a schimbat după input și a revenit la aspectul inițial. Regula se aplică și când modelul alege alt buton. Pentru taste fără coordonate verificarea folosește întreaga imagine. Acest istoric păstrează doar amprente și metadate în memorie. Mutarea ferestrei, animațiile sau schimbarea monitorului pot duce la un refuz prudent. Reformulările diferite pot fi tratate ca cereri noi.

Pe Wayland, clientul marchează momentul preluării fiecărui cadru din PipeWire. După o acțiune vizuală care poate modifica aplicația, clientul ignoră cadrele primite înainte de terminarea inputului, inclusiv la următoarea cerere. O simplă deplasare a cursorului poate lăsa imaginea statică. Jurnalul din terminal arată vârsta cadrului și dacă este același eșantion ca la trimiterea anterioară. Timpul măsurat indică primirea în client, fără a garanta că aplicația a terminat redesenarea.

## Scriere într-un câmp numit

Pentru o cerere simplă precum „Scrie Ana în câmpul Prenume”, Brain verifică dacă bugetul permite cel puțin două acțiuni. Permite întâi un singur clic stânga. După confirmare și o captură nouă, modelul caută semnele de focus în câmpul indicat. Dacă îl recunoaște și îl vede gol, poate propune scrierea valorii exacte o singură dată. Regula blochează trimiterea formularului și finalizarea prematură. Dacă destinația este ambiguă sau câmpul conține deja text, modelul primește instrucțiunea să ceară ajutor.

În modul vizual, modelul interpretează conturul câmpului, cursorul și valoarea afișată. Brain nu poate demonstra identitatea câmpului doar din coordonatele clicului. Dacă imaginea rămâne identică după tastare, oprește cererea fără repetare. Când este activată [verificarea AT-SPI](verification.md), apariția textului este verificată separat la final.

Regula acoperă formulări directe în română și engleză. Cererile compuse rămân la planificator. Pentru a introduce text literal în locul deja selectat, folosește o comandă fără destinație precum `Scrie „Ana”`.
