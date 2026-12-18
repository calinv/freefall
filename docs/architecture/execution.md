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

Un comutator poate afișa acțiunea disponibilă în locul stării curente. Modelul trebuie să verifice starea înainte și după interacțiune. Repetarea imediată a aceleiași comenzi este blocată în modul vizual. Două coordonate diferite pot indica același control, deci această regulă singură nu dovedește că un comutator a fost acționat o singură dată.

## Scriere într-un câmp numit

Pentru o cerere simplă precum „Scrie Ana în câmpul Prenume”, Brain verifică dacă bugetul permite cel puțin două acțiuni. Permite întâi un singur clic stânga. După confirmare și o captură nouă, modelul caută semnele de focus în câmpul indicat. Dacă îl recunoaște și îl vede gol, poate propune scrierea valorii exacte o singură dată. Regula blochează trimiterea formularului și finalizarea prematură. Dacă destinația este ambiguă sau câmpul conține deja text, modelul primește instrucțiunea să ceară ajutor.

În modul vizual, modelul interpretează conturul câmpului, cursorul și valoarea afișată. Brain nu poate demonstra identitatea câmpului doar din coordonatele clicului. Dacă imaginea rămâne identică după tastare, oprește cererea fără repetare. Când este activată [verificarea AT-SPI](verification.md), apariția textului este verificată separat la final.

Regula acoperă formulări directe în română și engleză. Cererile compuse rămân la planificator. Pentru a introduce text literal în locul deja selectat, folosește o comandă fără destinație precum `Scrie „Ana”`.
