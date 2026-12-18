# Planificare și modele

[Arhitectură](README.md) · [Nucleu](agent-core.md) · [Scenarii](scenarios.md)

## Cine alege pașii

Pentru o cerere simplă, Brain poate rezolva direct o scurtătură explicită sau poate da obiectivul modelului vizual. Pentru o cerere complexă, un planificator opțional poate propune obiective intermediare. În scenarii, autorul stabilește ordinea pașilor și condițiile de succes.

Planificatorul primește obiectivul și limitele. Propunerile lui nu modifică destinația autorizată, bugetul, permisiunile sau verificările cerute de utilizator. Modelul vizual primește pasul curent și obiectivul original. O revizuire păstrează pașii finalizați și consumul înregistrat.

## Implementarea locală

[Hermes](../../src/freefall/server/hermes_worker.py) propune inițial până la opt pași, prin MCP pe intrarea și ieșirea standard. Procesul folosește un director temporar, fără instrumente de execuție sau capturi de ecran. [Brain](../../src/freefall/server/visual_plan.py) validează forma planului. Un plan nevalid oprește cererea.

Profilul desktop Qwen3-VL 8B folosește același model local pentru planificare și interpretarea capturilor. La fel funcționează profilul 30B. Apelurile se fac succesiv. În profilul vizual Codex, Hermes folosește local Qwen 30B, iar modelul vizual primește separat cererea și capturile. Testele locale din acest proiect folosesc numai Ollama, implicit 8B. Nu selectăm automat alt model la eroare.

## Când poate fi revizuit planul

După două răspunsuri consecutive fără comandă utilizabilă, Brain poate cere o singură revizuire. Pasul curent trebuie să fie neatins. Dacă s-a trimis deja input pentru acest pas, așteptăm o dovadă sau oprim cererea. Un refuz ori o verificare nereușită nu justifică o nouă acțiune.

Hermes primește obiectivul inițial, pașii deja finalizați, pașii neîncepuți și numărul de acțiuni rămase. Se folosește același model de planificare. Brain respinge o listă neschimbată, obiective duplicate sau un plan care depășește limitele. După revizuire, blochează repetarea exactă a comenzilor de input anterioare. Două clicuri la coordonate diferite pot avea totuși același efect. Modelul poate interpreta greșit starea aplicației.

## Criteriul pentru extinderea autonomiei

Comparăm aceeași situație inițială, țintă și limită de acțiuni. Urmărim finalizările verificate independent, intervențiile umane, finalizările false, repetările și durata. Extinderea replanificării cere probe că operațiile cu rezultat incert nu sunt retrimise. Memoria persistentă rămâne o opțiune separată.
