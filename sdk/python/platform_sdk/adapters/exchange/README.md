# Exchange

`await portal.adapters.exchange.inbox()` liest mit `exchange:mail-read` die neuesten 20
Nachrichten als Liste mit `sender`, `subject` und `received` (Datum mit Zeitzone).
Keine Inhalte oder Anhänge. Ohne Adapter meldet der Entwicklungsmodus `not-implemented`.
Bei fehlender Berechtigung gilt `scope-not-granted`, sonst die Standardfehler des SDK.
