# Planificare și modele

[Arhitectură](README.md) · [Nucleu](agent-core.md) · [Scenarii](scenarios.md)

## Cine alege pașii

Pentru o cerere simplă, Brain poate rezolva direct o scurtătură explicită sau poate da obiectivul modelului vizual. Pentru o cerere complexă, un planificator opțional poate propune obiective intermediare. În scenarii, autorul stabilește ordinea pașilor și condițiile de succes.

Planificatorul primește obiectivul și limitele. Propunerile lui nu modifică destinația autorizată, bugetul, permisiunile sau verificările cerute de utilizator. Modelul vizual primește pasul curent și obiectivul original. O revizuire păstrează pașii finalizați și consumul înregistrat.

## Implementarea locală

Când opțiunea **Planificator local Hermes** este activă, [Brain](../../src/freefall/server/visual_plan.py) pornește un singur [server MCP Hermes](../../src/freefall/server/hermes_worker.py) la deschiderea sesiunii vizuale autorizate. Procesul folosește un director temporar și o conexiune privată prin intrarea și ieșirea standard. Singura destinație de rețea este Ollama local, la `127.0.0.1:11434`. Nu trebuie pornit manual un serviciu suplimentar.

Serverul încarcă biblioteca Hermes o dată. Fiecare plan și fiecare revizuire au un context de conversație propriu, deoarece agentul memorează instrucțiunile primite. Planificatorul primește text și propune până la opt obiective. Brain validează planul și trimite modelului vizual captura curentă, cererea și pasul activ. Un plan nevalid oprește cererea înainte de input.

La **Stop**, Brain închide serverul și șterge directorul temporar. Anularea în timpul planificării sau pierderea conexiunii poate necesita un proces nou la cererea următoare. O cerere întreruptă nu se retrimite automat.

Profilul desktop Qwen3-VL 8B folosește același model local pentru planificare și interpretarea capturilor. La fel funcționează profilul 30B. Apelurile se fac succesiv. În profilul vizual Codex, Hermes folosește local Qwen 30B, iar modelul vizual primește separat cererea și capturile. Testele locale din acest proiect folosesc numai Ollama, implicit 8B. Nu selectăm automat alt model la eroare.

## Când poate fi revizuit planul

După două răspunsuri consecutive fără comandă utilizabilă, Brain poate cere o singură revizuire. Pasul curent trebuie să fie neatins. Dacă s-a trimis deja input pentru acest pas, așteptăm o dovadă sau oprim cererea. Un refuz ori o verificare nereușită nu justifică o nouă acțiune.

Hermes primește obiectivul inițial, pașii deja finalizați, pașii neîncepuți și numărul de acțiuni rămase. Se folosește același model de planificare. Brain respinge o listă neschimbată, obiective duplicate sau un plan care depășește limitele. După revizuire, blochează repetarea exactă a comenzilor de input anterioare. Două clicuri la coordonate diferite pot avea totuși același efect. Modelul poate interpreta greșit starea aplicației.

## Criteriul pentru extinderea autonomiei

Comparăm aceeași situație inițială, țintă și limită de acțiuni. Urmărim finalizările verificate independent, intervențiile umane, finalizările false, repetările și durata. Extinderea replanificării cere probe că operațiile cu rezultat incert nu sunt retrimise. Memoria persistentă rămâne o opțiune separată.
