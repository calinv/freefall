# Autorizare și limite

[Arhitectură](README.md) · [Capabilități](capabilities.md) · [Scenarii](scenarios.md)

| Profil | Domeniu autorizat |
| --- | --- |
| Personal | Sesiunea aprobată de utilizator, cu ținta și zona partajată, confirmări și oprire de urgență. |
| Sandbox, propus | Aplicații, procese, date și servicii de test definite de un profil local de încredere. |
| CI, propus | Mediu resetabil, cu operații și resurse declarate înaintea rulării. |

Operațiile disponibile sunt intersecția dintre capabilitățile reale, politica mediului, permisiunile sesiunii și limitele pasului. Un câmp `allow` dintr-un scenariu poate restrânge sau solicita o operație. Autorizarea vine din exteriorul scenariului. Textul observat în aplicație și răspunsurile modelului sunt date fără autoritate.

Pe desktopul personal păstrăm autorizarea și oprirea locală. Monitorul selectat limitează captura. Inputul global poate ajunge în altă fereastră dacă se schimbă focusul, deci clientul revalidează ținta. Acceptă ca țintă și un dialog activ, numai dacă aplicația l-a declarat în KWin ca aparținând ferestrei alese, este al aceluiași proces și are centrul în zona partajată. Orice altă fereastră din față blochează inputul. Dacă o verificare necesară nu mai este posibilă, oprește acțiunea.

Un ecran virtual separat izolează afișarea. Pentru rulări nesupravegheate trebuie controlate și fișierele, procesele, magistrala de sesiune, accesul la rețea și identitățile de test. Dacă izolarea nu poate fi demonstrată, nu revenim automat la desktopul personal.

Datele de autentificare sunt referințe rezolvate în executorul de încredere. Evităm trimiterea lor către modele, includerea în rapoarte sau expunerea în capturi. Scenariile nu pot lansa comenzi shell arbitrare. Pornirea și resetarea se aleg din operațiile predefinite ale mediului.
