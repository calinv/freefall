# Planificare și modele

[Arhitectură](README.md) · [Nucleu](agent-core.md) · [Scenarii](scenarios.md)

## Cine alege pașii

Pentru o cerere simplă, Brain poate rezolva direct o scurtătură explicită sau poate da obiectivul modelului vizual. Pentru o cerere complexă, un planificator opțional poate propune obiective intermediare. În scenarii, autorul stabilește ordinea pașilor și condițiile de succes.

Planificatorul primește obiectivul și limitele. Propunerile lui nu modifică destinația autorizată, bugetul, permisiunile sau verificările cerute de utilizator. Modelul vizual primește pasul curent și obiectivul original. În viitor, o replanificare va păstra și rezultatele deja confirmate, inclusiv operațiile care s-ar putea să fi avut efect.

## Implementarea locală

[Hermes](../../src/freefall/server/hermes_worker.py) propune o singură dată până la opt pași, prin MCP pe intrarea și ieșirea standard. Procesul folosește un director temporar, fără instrumente de execuție sau capturi de ecran. [Brain](../../src/freefall/server/visual_plan.py) validează forma planului. Un plan nevalid oprește cererea.

Profilul desktop Qwen3-VL 8B folosește același model local pentru planificare și interpretarea capturilor. La fel funcționează profilul 30B. Apelurile se fac succesiv. În profilul vizual Codex, Hermes folosește local Qwen 30B, iar modelul vizual primește separat cererea și capturile. Testele locale din acest proiect folosesc numai Ollama, implicit 8B. Nu selectăm automat alt model la eroare.

## Criteriul pentru extinderea autonomiei

Comparăm aceeași situație inițială, țintă și limită de acțiuni. Urmărim finalizările verificate independent, intervențiile umane, finalizările false, repetările și durata. Activăm replanificarea la blocaj după ce demonstrăm că nu retrimite operații cu rezultat incert. Memoria persistentă rămâne o opțiune separată.
