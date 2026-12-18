# Verificări și rezultate

[Arhitectură](README.md) · [Execuție](execution.md) · [Scenarii](scenarios.md)

Un răspuns pozitiv al clientului confirmă trimiterea inputului. O captură mai nouă permite inspectarea efectului. O verificare independentă compară o valoare observată cu o așteptare fixată înaintea acțiunii. Aceste informații se păstrează separat.

În prezent, Brain înregistrează intern sursa finalizării unui pas. Pentru pașii Hermes, modelul vizual descrie rezultatul și Brain verifică numărul pasului și formatul descrierii. În modul privat, [verificările literale](../../src/freefall/server/interactive.py) caută valoarea cerută în tabelul de accesibilitate asociat unei capturi proaspete. Ele încă nu sunt disponibile în modul vizual general.

## Verdictul propus pentru scenarii

| Verdict | Condiție |
| --- | --- |
| PASSED | Toate așteptările obligatorii au fost confirmate independent, pe ținta potrivită. |
| FAILED | O observație validă contrazice așteptarea după termenul acordat aplicației. |
| UNVERIFIED | Lipsește o verificare independentă sau sursa de dovezi a devenit indisponibilă. |
| BLOCKED | Lipsesc permisiuni, resurse ori condiții necesare pentru continuare. |
| CANCELLED | Utilizatorul sau orchestratorul a oprit rularea. |

Un pas fără verificări poate contribui la progres, însă rămâne neverificat. Un raport strict nu marchează o rulare ca trecută dacă un pas obligatoriu a rămas neverificat. Pentru un test de persistență citim valoarea după reîncărcare. Un mesaj de succes afișat înaintea reîncărcării dovedește doar că mesajul a apărut.

Raportul va include metoda de input, sursa observației, pasul, durata, consumul și motivul verdictului. Salvarea capturilor și a textelor sensibile cere o politică explicită de confidențialitate.
