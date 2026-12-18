# Nucleul comun

[Arhitectură](README.md) · [Planificare](planning.md) · [Execuție](execution.md)

Unitatea comună este o cerere cu un obiectiv și o țintă autorizată. Textul, transcrierea vocală și datele unui scenariu se transformă în aceeași reprezentare internă. Păstrăm originea cererii pentru autorizare, memorie și audit. Un apel MCP nu dobândește drepturile unei cereri introduse direct de utilizator.

| Concept propus | Ce păstrăm |
| --- | --- |
| Cerere | Identificator, origine, obiectiv original, țintă, profil, strategie și buget total |
| Plan | Versiune, pași ordonați, pas curent și autorul planului |
| Pas | Obiectiv, restricții, rezultate așteptate, stare și observații relevante |
| Observație | Identitatea țintei, sursă, secvență, moment, geometrie și date filtrate |
| Acțiune | Identificator unic, operație, argumente validate, țintă și observație de referință |
| Rezultat | Confirmarea executorului, dovezi, verdict, consum și motivul opririi |

Aceste concepte sunt interne. Introducem câmpuri noi în protocol doar dacă trebuie să traverseze granița dintre Brain și client.

## Responsabilități

[Motorul activ](planning.md) alege următoarea acțiune. Brain gestionează observațiile, evaluează propunerile și urmărește bugetul. Clientul verifică din nou ținta și permisiunile imediat înainte de input. Un executor izolat controlează numai aplicațiile alocate rulării sale. Fiecare comandă are un singur executor.

La schimbarea ferestrei, invalidăm identificatorii de elemente și coordonatele observației vechi. Trecerea între aplicații într-un obiectiv autonom cere o schimbare explicită a țintei în limitele autorizate. O sesiune fixată pe o singură fereastră rămâne restrânsă la ea.

## Puncte de integrare actuale

Pornim de la [bucla Brain](../../src/freefall/brain/loop.py), [sesiune](../../src/freefall/server/session.py), [execuția prin client](../../src/freefall/server/dispatch.py) și [starea clientului Rust](../../clients/core/src/session.rs). Extragem treptat regulile generale. Păstrăm testele și traseele existente până când înlocuitorii lor acoperă aceleași garanții.
