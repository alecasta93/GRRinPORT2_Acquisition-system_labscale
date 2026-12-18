# Aggiornamento v1.1.5 — canale 1, durate e rimescolamento

## Installazione nella stessa app

1. Scarica i dati, premi Ferma tutto e arresta l'app. Togli alimentazione agli attuatori per aggiornare. Il canale 0 sospetto deve restare scollegato.
2. Fai una copia della cartella dell'app, compresa data, a programma fermo. Non cancellare i database o i file WAL.
3. Estrai lo ZIP AGGIORNAMENTO e sostituisci python, assets e sketch nella stessa app. Includi il nuovo python/mixing.py. Conserva data e il tuo app.yaml funzionante con i permessi USB/RS485. Non importare lo ZIP come app nuova.
4. Aggiorna obbligatoriamente anche sketch/sketch.ino: solo il nuovo firmware usa il canale 1 e accetta le nuove durate e la sospensione delle letture. Stesse librerie, nessuna nuova dipendenza.
5. Run, ricaricamento completo della dashboard, verifica v1.1.5 e PAUSA/OFF. Controlla prima un breve ON/OFF della valvola sul canale 1, osservando fisicamente che chiuda. Una conferma del registro GPIO non verifica il funzionamento del MOSFET o il flusso reale.
6. Verifica gli orari salvati e abilita Riprendi per i canali desiderati. Sono conservati dati, impostazioni, password, Telegram, Drive e avvio automatico della stessa app.

## Collegamento aria

Elettrovalvola sul canale fisico 1 Adafruit, GPA1 del MCP23017 0x20. Nel registro OLATA il comando aria e ora 0x02; il bit del vecchio canale 0 non viene attivato. Nel protocollo Python aria rimane bit 0 (mask=1), acqua bit 1 (mask=2): questi bit logici non sono numeri di morsetto. Non occorre modificare gli orari o il cablaggio Gravity della pompa su D5.

Il software non puo riparare un'uscita in corto o confermare la salute degli altri canali. Non usare il vecchio canale e non misurare resistenze su circuiti alimentati.

## Durate

Nessun limite applicativo di 600 secondi per aria/acqua o impulsi manuali. Le fasce giornaliere sono definite da ON/OFF diversi in Europe/Rome; OFF prima di ON attraversa mezzanotte. Le sovrapposizioni restano rifiutate, anche entro lo stesso canale; nessuna attesa minima viene imposta fra gli orari. Fasce consecutive comportano un breve OFF di transizione e possono quindi avere un ON effettivo leggermente piu corto.

Restano STOP, spegnimento per perdita del consenso Python (3 s), OFF all'orario originale, interblocco, errore di registrazione e gestione dei salti dell'orologio. I rinnovi non allungano l'OFF. Per impulsi manuali eccezionalmente lunghi oltre la capacita del singolo frame int32 in millisecondi, si usa temporaneamente il solo consenso locale; quando il residuo rientra nel frame viene impostata anche la scadenza MCU. Non viene introdotto un nuovo limite di durata al posto dei 600 s.

## Pausa rimescolamento

- Premi Pausa rimescolamento con accesso operatore. Sono bloccati nuovi ON e messi in pausa entrambi gli attuatori. Attendi entrambe le uscite OFF e verifica fisicamente prima di intervenire.
- Si sospendono letture RS485 e acquisizione ADC/Thermo del firmware. Le notifiche gia in transito vengono ignorate; un ciclo RS485 iniziato prima della pausa non viene salvato dopo la richiesta. Nessun dato precedente viene cancellato e non si riempiono i buchi con valori ripetuti.
- La dashboard, le tracce OFF, il registro, Cloudflare e i servizi restano attivi. La pausa intenzionale non genera nuovi allarmi di campioni o sensori mancanti; gli errori reali di archivio, controllo e disco continuano a essere verificati. Gli allarmi fisici preesistenti non vengono dichiarati rientrati senza una nuova misura.
- Inizio/fine UTC, identificativo e stato aperto/chiuso sono salvati in modo persistente; una pausa attiva resta tale anche dopo riavvio. La scheda non riparte da sola con l'esperimento ancora in rimescolamento.
- Premi Termina rimescolamento e riprendi letture. Dopo i primi campioni validi, premi separatamente Riprendi aria/acqua se vuoi riabilitare le fasce future. Nessun recupero delle fasce saltate o degli impulsi manuali interrotti.
- Gli Excel scaricati/generati dalla nuova versione contengono il foglio Rimescolamenti. Una pausa che attraversa mezzanotte compare nei giorni interessati che hanno campioni. Gli Excel gia archiviati o caricati su Drive non sono riscritti retroattivamente; gli eventi sono anche nel registro e nel CSV eventi.
- Le pause sono grigie su temperature/ADC quando la finestra storica le comprende. Le curve non collegano i punti attraverso una pausa, anche breve. Durante una pausa in corso lo storico dei campioni puo fermarsi all'ultima misura: il banner live indica che la pausa e attiva.

Acquisizione nominale ogni 2 s, ombreggiature blu aria/verde acqua, grafici adattivi ed esportazioni integrali conservati. Collaudo su UNO Q necessario; nessuna installazione o attuazione reale e stata eseguita dall'assistente.
