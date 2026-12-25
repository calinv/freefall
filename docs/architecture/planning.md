# Cine decide următoarea acțiune

[Arhitectură](README.md) · [Nucleu](agent-core.md) · [Scenarii](scenarios.md)

## Cele două moduri de control vizual

Înainte de autorizare, alegi motorul în clientul desktop. Pentru schimbare, oprești partajarea și autorizezi o nouă sesiune. Clientul transmite alegerea către Brain prin `FREEFALL_HERMES`.

| Motor | Valoare | Cine decide |
| --- | --- | --- |
| **Freefall nativ** (implicit) | `0` | Brain interpretează cererea și aplică [regulile native](execution.md). Poate rezolva direct o scurtătură sau cere modelului vizual următoarea comandă. |
| **Hermes Agent** | `agent` | Agentul Hermes primește cererea și capturile. Alege câte o acțiune în aceeași conversație cu modelul ales, până la răspunsul final sau oprire. |

Hermes Agent folosește profilul Ollama selectat, `qwen3.8:27b` (implicit) sau `qwen3-vl:8b-instruct`, ori **Codex · ChatGPT** la alegerea explicită a utilizatorului. O eroare la Qwen nu activează Codex. Vezi [instalarea și autentificarea](../../clients/README.md#hermes-agent).

## Cum circulă datele în Hermes Agent

1. [Brain](../../src/freefall/server/hermes_transport.py) pornește la prima cerere un proces Python separat, cu director temporar și un canal privat prin intrarea și ieșirea standard. Modelul rămâne fix pe durata sesiunii. Pentru Qwen, filtrul Python permite doar Ollama pe `127.0.0.1:11434`. Pentru Codex, permite conexiuni pe portul 443 la adresele rezolvate pentru `chatgpt.com` și `auth.openai.com`. Acest filtru nu oferă izolarea unui container.
2. [Procesul Hermes](../../src/freefall/server/hermes_runtime.py) creează un agent nou pentru fiecare cerere. Trimite textul, limita de acțiuni și captura inițială modelului. Singurul instrument disponibil este `freefall`. Agentul nu primește acces la shell, la serverul MCP general sau la dispozitivele de input.
3. Instrumentul propune o comandă. Coordonatele se raportează la captura întreagă, pe o scară de la 0 la 1000 pe fiecare axă. Brain verifică propunerea și bugetul. Clientul aplică restricțiile locale înainte de input.
4. Brain întoarce rezultatul, bugetul rămas și captura, inclusiv detaliul mărit la `inspect`. Modelul indică starea vizibilă și obiectivul rămas la fiecare apel. Are istoricul textual și cel mult două observații vizuale. După o încercare blocată primește doar cea mai recentă captură disponibilă. Pentru `type`, agentul trebuie să confirme explicit că a observat focusul în câmpul cerut. Brain păstrează pentru comparație cadrul de după gestul de focalizare, inclusiv după actualizarea capturii. Scrierea cere înainte un gest de focalizare, de regulă un clic. Excepție: dacă ultima tastă a deschis un dialog, modelul local primește separat doar zona apărută, fără cerere și fără text, și trebuie să confirme un câmp activ. Dacă nu confirmă, dacă ecranul se schimbă sau dacă modelul este Codex, rămâne obligatoriu clicul.
5. Răspunsul final al modelului rămâne o evaluare. Pentru a confirma separat un rezultat, folosește [verificarea locală](verification.md).

### Verificarea butonului înainte de clic

La fiecare `click`, agentul declară în `effect` schimbarea dorită, în cel mult șase cuvinte simple în engleză. Fără acest câmp, clicul nu pleacă. Cu un profil Ollama, Brain cere apoi aceluiași model local să citească un decupaj mărit din jurul punctului, fără cererea utilizatorului sau efectul declarat. Dacă răspunsurile diferă, un al doilea apel, doar cu text, stabilește dacă butonul face inversul.

Brain oprește clicul numai la o contradicție clară, de exemplu `pause` pe un buton care oferă `play`. Agentul primește starea `satisfied`, fără consum din buget, și continuă cu pasul următor. În Istoric apare **Stare deja atinsă**, iar în jurnal motivul `opposite`. O citire neclară, fără legătură sau eșuată lasă clicul să treacă, pentru că pictogramele mici pot fi confundate. Verificarea nu acoperă ordinea greșită a pașilor, dublul clic, tastele sau profilul Codex, unde ar consuma din abonament.

Dacă zona vizată se schimbă cât timp modelul decide, acțiunea nu pleacă. Agentul primește ecranul nou cu starea `changed`, fără consum din buget, și alege din nou. După trei schimbări la rând fără o acțiune executată, cererea se încheie neconfirmată.

După un clic, Brain urmărește timp de încă o acțiune amprenta vizuală a zonei de 32 × 32 de pixeli din jurul țintei. Dacă zona se schimbă și apoi revine exact la aspectul inițial, Hermes îi prezintă modelului captura actuală și descrierea pe care a dat-o anterior acelei stări. Acest indiciu poate ajuta când aplicația îndeplinește automat un pas. Nu confirmă rezultatul și nu autorizează acțiuni. Animațiile și schimbările de aspect pot împiedica detectarea revenirii.

[Adaptorul de sesiune](../../src/freefall/server/agent_session.py) gestionează comenzile vizuale în ținta autorizată. Selecția ferestrei, lansarea și schimbarea aplicațiilor prin comenzile desktop rămân operații locale separate. Agentul nu poate lărgi singur zona autorizată.

### Planul afișat în Istoric

Hermes solicită lista de pași în primul apel al instrumentului, în aceeași conversație cu imaginea și comanda. Brain păstrează prima listă validă și transmite prin `visual.trace` planul propus și scopul declarat pentru fiecare acțiune, inclusiv încercările blocate. Lista este opțională. Clientul nu deduce ce pași au fost îndepliniți din numărul de clicuri. O acțiune poate îndeplini mai multe obiective, iar unul dintre obiective poate necesita mai multe acțiuni.

După trei repetări blocate ale ultimei acțiuni executate, Brain oprește cererea ca neverificată. O nouă acțiune confirmată de client resetează contorul. O simplă inspecție a capturii îl păstrează.

La **Stop**, Brain închide procesul și șterge directorul temporar. O întrerupere sau o eroare de comunicare poate necesita pornirea unui proces nou. Brain nu retrimite automat cererea întreruptă.

## Evaluare

Comparăm aceeași situație inițială, țintă și limită de acțiuni. Urmărim rezultatele verificate independent, intervențiile umane, finalizările false, repetările și durata.
