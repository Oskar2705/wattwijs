# Wattwijs voor iOS

Een eigen iPhone-app rond de Wattwijs-webapp, met:

- **de hele webapp** in een eigen venster (zonder Safari-balken), dus elke update op de server zit er meteen in;
- **een widget** voor het beginscherm (klein en middel): zonnepanelen, verbruik, net, warmtepomp, stroomprijs en kamertemperatuur;
- **meldingen via Apple (APNs)** in plaats van Web Push; de keuzes per soort melding werken hetzelfde.

Verspreiden gaat via **TestFlight**: je hoeft de app niet in de App Store te zetten, en met automatische updates aan
krijgt de telefoon elke nieuwe build vanzelf. Een TestFlight-build is 90 dagen geldig, dus upload minstens eens per
drie maanden een nieuwe.

## 1. Eenmalig in je Apple-ontwikkelaarsaccount

1. **Sleutel voor meldingen**: developer.apple.com → Certificates, Identifiers & Profiles → **Keys** → **+** →
   vink *Apple Push Notifications service (APNs)* aan → Continue → Register → **Download**. Je krijgt een bestand
   `AuthKey_XXXXXXXXXX.p8`; dat kun je maar één keer downloaden, bewaar het goed. Noteer de **Key ID**.
2. **Team ID**: developer.apple.com → Membership details.
3. De **App ID** met Push Notifications maakt Xcode zelf aan bij de eerste keer bouwen (automatische ondertekening).

## 2. Server instellen

Zet de sleutel in de map `data` naast `docker-compose.yml` als `apns.p8`, en vul in `.env`:

```
APNS_KEY_ID=XXXXXXXXXX
APNS_TEAM_ID=ABCDE12345
APNS_TOPIC=nl.example.wattwijs
```

`APNS_TOPIC` is precies de bundle-ID uit stap 3. Herstart daarna de server (`docker compose up -d --build`).

## 3. App bouwen op een Mac

Nodig: Xcode 26 of nieuwer (oudere versies accepteert Apple niet meer voor TestFlight) en [XcodeGen](https://github.com/yonaskolb/XcodeGen) (`brew install xcodegen`).

```
cd ios
cp Local.xcconfig.example Local.xcconfig   # en vul je eigen naam, bundle-ID, Team ID en serveradres in
xcodegen                                    # maakt Wattwijs.xcodeproj
open Wattwijs.xcodeproj
```

Kies bovenin je iPhone en druk op ▶︎ om te testen. Builds rechtstreeks vanuit Xcode krijgen meldingen via Apples
testomgeving; de server weet dat, want de app geeft het zelf door.

Na het aanpassen van `project.yml` of het toevoegen van bestanden: opnieuw `xcodegen` draaien.

## 4. Via TestFlight naar de telefoon

1. App Store Connect → Apps → **+** → New App, met dezelfde bundle-ID (de App Store-pagina hoef je niet in te vullen).
2. In Xcode: kies *Any iOS Device* → Product → **Archive** → Distribute App → **TestFlight & App Store** → Upload.
   Verhoog `CURRENT_PROJECT_VERSION` in `project.yml` bij elke nieuwe upload.
3. App Store Connect → TestFlight → **Internal Testing**: maak een groep en voeg de tester toe. Een interne tester moet
   gebruiker zijn in App Store Connect (Users and Access → **+**, bijvoorbeeld met de rol *Customer Support*);
   interne builds hoeven niet door Apples keuring.
4. Op de telefoon: de app **TestFlight** installeren, de uitnodiging accepteren, de app installeren en bij de app
   **Automatic Updates** aanzetten.
5. In de app: het belletje rechtsboven → **Meldingen aanzetten**, en de widget op het beginscherm zetten.

## Goed om te weten

- De server is in deze opzet alleen via Tailscale bereikbaar. Laat Tailscale op de telefoon altijd aan staan, anders
  ziet de app een foutscherm en ververst de widget niet. Meldingen komen wel altijd binnen (die lopen via Apple).
- iOS bepaalt zelf hoe vaak een widget ververst, meestal elke 15 tot 30 minuten.
- Een export (CSV) opent in Safari.
