# Verificări și rezultate

[Arhitectură](README.md) · [Execuție](execution.md) · [Scenarii](scenarios.md)

Un răspuns pozitiv al clientului confirmă trimiterea inputului. O captură mai nouă permite inspectarea efectului. O verificare independentă compară o valoare observată cu o așteptare fixată înaintea acțiunii. Aceste informații se păstrează separat.

În prezent, Brain înregistrează intern sursa finalizării unui pas. În [Hermes Agent](planning.md), rezumatul final reprezintă interpretarea modelului. Pentru confirmare independentă verificăm efectul în aplicație. În modul privat, [verificările literale](../../src/freefall/server/interactive.py) caută valoarea cerută în tabelul de accesibilitate asociat unei capturi proaspete.

## Verificarea locală a unui text nou

În clientul desktop, după autorizare, selectează o fereastră anume și bifează **Verifică text nou prin AT-SPI**. Introdu textul exact așteptat după comandă, de exemplu `Salvat`. Opțiunea se aplică unei singure comenzi în acea fereastră. Rămâne dezactivată implicit. Câmpul separat permite verificarea fără a include rezultatul așteptat în instrucțiunea către model.

1. Clientul activează fereastra și verifică titlul curent, procesul, momentul pornirii lui, geometria și zona partajată. [Cititorul AT-SPI](../../clients/linux/src/ax.rs) caută o singură fereastră vizibilă cu acest titlu în procesul ales. Admite o diferență de cel mult două unități logice la rotunjirea fiecărei coordonate și dimensiuni.
2. Dacă textul este deja prezent sau citirea inițială nu poate stabili absența lui, clientul oprește comanda înaintea inputului în aplicație. Activarea ferestrei poate fi deja vizibilă.
3. După o cerere încheiată cu input confirmat, clientul cere un cadru nou și repetă verificarea. O potrivire exactă în valoarea unui element sau în titlul unui element care nu este câmp de editare trebuie să aibă centrul în fereastră și în zona partajată. KWin verifică din nou focusul, geometria și suprapunerea la punctul găsit.
4. [Rezultatul local](../../clients/desktop/src/verification.rs) se afișează cu numărul cadrului. Nu trimitem arborele AT-SPI sau valoarea de verificat ca date suplimentare către Brain. Captura obișnuită poate conține textul afișat. Citirea are o limită de cinci secunde per proces auxiliar și nu schimbă setarea de accesibilitate a desktopului.

Verificarea observă o schimbare între două citiri. Nu demonstrează cauzalitatea sau persistența după reîncărcare. Textul tranzitoriu poate dispărea înainte de citirea finală. Unele aplicații Wayland nu publică poziții globale utilizabile. Înainte de finalizare, Brain solicită verificarea printr-un identificator unic. Clientul răspunde cu identificatorul, numărul cadrului și rezultatul boolean. O confirmare validă încheie ultimul pas cu sursa accesibilitate. O verificare neconcludentă oprește cererea fără repetarea inputului.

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
