# KiCadGen

KiCadGen è un'applicazione desktop per Windows che costruisce un componente
per KiCad — footprint (`.kicad_mod`), simbolo elettrico (`.kicad_sym`) e
modello STEP (`.step`) — a partire dai documenti del costruttore e dalle
fotografie del pezzo. Legge i documenti con un modello di intelligenza
artificiale, trasforma quello che il modello ha letto in geometria con regole
deterministiche, permette di rivedere e correggere ogni risultato e installa
il componente in una libreria KiCad.

English version: [README.md](README.md).

> La lettura AI è un punto di partenza, non uno strumento di misura. Controlla
> numerazione dei pin, quote, orientamento e distanze sui documenti del
> costruttore prima di usare un risultato in una scheda.

| Ingresso: una foto dall'alto e i documenti | Risultato: il modello STEP del modulo |
|---|---|
| <img src="docs/ESP32/AltaRisoluzione.jpg" alt="Foto dall'alto di una scheda di sviluppo ESP32-S3" width="180"> | <img src="docs/images/it-step-model.png" alt="Modello STEP generato da KiCadGen per la stessa scheda" width="600"> |

## Come funziona

```mermaid
flowchart LR
    subgraph IN["I tuoi ingressi"]
        D["Documenti<br/>datasheet, pinout,<br/>disegno quotato"]
        P["Foto dall'alto<br/>(solo schede)"]
        T["Tipologia del componente"]
    end
    subgraph AN["Analisi"]
        AI["Il modello AI legge<br/>i documenti"]
        DET["Il rilevatore locale<br/>trova i corpi"]
        RULES["Regole deterministiche<br/>trasformano le letture in mm"]
    end
    subgraph REV["Tu rivedi"]
        R1["Finestra di revisione<br/>corpi sulla foto"]
        R2["Editor di footprint,<br/>simbolo e STEP"]
    end
    subgraph OUT["Risultati"]
        FP[".kicad_mod<br/>footprint"]
        SY[".kicad_sym<br/>simbolo"]
        ST[".step<br/>modello 3D"]
    end
    KI["Libreria KiCad<br/>di progetto o globale"]

    D --> AI
    T --> AI
    P --> DET
    AI --> RULES
    DET --> RULES
    RULES --> R1 --> R2
    R2 --> FP & SY & ST
    FP & SY & ST --> KI
```

Ogni passo lascia le sue tracce nella cartella del progetto (risposte AI,
costi, log) e niente arriva a KiCad finché non lo installi. Le risposte AI
sulle foto sono in cache: ripetere la stessa richiesta sulla stessa foto non
si paga di nuovo.

## Scopo e non-obiettivi

- **Componenti singoli** (a fori passanti o SMD): piazzole, fori e corpo dal
  datasheet; il simbolo elettrico dal pinout.
- **Schede con componenti montati** (moduli, breakout, con contatti passanti o
  castellated): oltre al footprint e al simbolo, KiCadGen ricostruisce gli
  **ingombri meccanici** dei corpi visibili in una foto dall'alto — posizione,
  dimensioni e orientamento — così il modello STEP mostra che cosa occupa spazio
  sulla scheda.
- **Non** è reverse engineering: i corpi sono volumi generici, oppure modelli
  della libreria 3D di KiCad scelti perché le misure coincidono. Nomi esatti,
  valori elettrici e marcature non sono l'obiettivo.
- **Le altezze lette da una sola foto dall'alto sono stime**, non misure. Il
  programma lo dichiara ovunque un'altezza sia stimata; verifica altezze e
  distanze critiche con disegni quotati o con una misura.
- L'inventario AI non garantisce di aver trovato tutti i corpi, né che ogni
  rettangolo sia un corpo: per questo esiste la finestra di revisione.

## Installazione

### Installer per Windows

Scarica `KiCadGen-X.Y.Z.msi` dalle Release di GitHub e segui
[docs/INSTALLATION-WINDOWS.md](docs/INSTALLATION-WINDOWS.md) (prerequisiti,
chiavi API, dove vanno i file, aggiornamento e disinstallazione). Come si
costruiscono eseguibile e MSI: [docs/PACKAGING-WINDOWS-MSI.md](docs/PACKAGING-WINDOWS-MSI.md).

### Dai sorgenti

Requisiti:

- Python 3.11 o successivo (la build di rilascio usa il 3.13);
- i pacchetti di `requirements.txt` (PyQt6, Pillow, OpenCV, pyvista,
  pyvistaqt, python-dotenv, pytest);
- facoltativo: **FreeCAD** con `freecadcmd` (modelli STEP). Senza, si ottengono
  comunque footprint e simbolo; la finestra di avanzamento dice quale passo
  non può essere eseguito e perché;
- facoltativo: **KiCad 10 o successivo**: il suo PCB Editor (`pcbnew`) e
  l'Editor di schemi (`eeschema`) aprono «Apri in KiCad» (passo 2 della
  scheda KiCad); `kicad-cli` serve all'installazione della libreria globale e
  alla prova di caricamento reale del controllo del componente (passo 1), che
  senza di esso esegue gli altri controlli e salta solo quella. I
  file generati usano i formati di KiCad 10 (footprint `20260206`, libreria di
  simboli `20251024`), che KiCad 8 e 9 non leggono;
- rilevatori locali facoltativi: `requirements/yolo.txt` (ONNX Runtime, per
  pesi YOLO `.onnx`), `requirements/yolo-pt.txt` (Ultralytics/PyTorch, per pesi
  `.pt`), `requirements/smd.txt` (PyTorch/torchvision, per la rete SMD locale).
  I pesi non sono nel repository: i rilevatori vanno in `models/yolo/`, la rete
  SMD in `models/smd/`.

**Pesi dei modelli.** Il setup Windows contiene tutti i rilevatori ONNX (il
modello base e le esportazioni ONNX dei tre checkpoint di sviluppo, circa
330 MB). Dai sorgenti, scarica gli stessi file in `models/yolo/` con
`python tools/fetch_model_weights.py`: li prende dalla release permanente
[models](https://github.com/MirkoUgoliniDev/KiCad-ComponentGenerator/releases/tag/models)
di GitHub e verifica ogni SHA-256 con `packaging/model-weights.json`. Tra
questi c'è la rete SMD come esportazione ONNX (`models/smd/smd_classifier.onnx`).
I checkpoint `.pt` non sono pubblicati; `tools/export_yolo_onnx.py` e
`tools/export_smd_onnx.py` convertono un checkpoint nell'ONNX che il setup legge.

**Rilevatore predefinito dai sorgenti.** Avviato dai sorgenti, il rilevamento
foto parte da *YOLO + rete SMD locale (v3)*, che richiede la rete SMD e il
rilevatore YOLOv8m: o i checkpoint `.pt` (`models/smd/smd_classifier.pt`,
`models/yolo/pcb_component_detector_yolov8m_best.pt`, con i pacchetti di
`requirements/smd.txt` e `requirements/yolo-pt.txt`) o le loro esportazioni
ONNX, che `tools/fetch_model_weights.py` scarica e che bastano con il solo
`requirements/yolo.txt`. Un checkout nuovo non ha le cartelle `models/`: le
crea lo strumento di scaricamento. Senza di
essi l'analisi di una scheda si ferma con un avviso prima di qualunque chiamata
a pagamento; per lavorare senza pesi locali scegli un'altra voce in
**Rilevamento foto** (per esempio *AI (attuale)*) nel riquadro **Strumenti AI**.

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe main.py
```

L'interprete si chiama direttamente perché la politica di esecuzione
predefinita di PowerShell blocca `.venv\Scripts\Activate.ps1`. Funziona anche
`python main.py`: passa all'interprete della `.venv` del progetto quando esiste.
`python main.py --check-runtime` controlla import e risorse necessarie senza
aprire finestre, leggere `.env` o chiamare un'AI.

KiCad viene cercato tramite la variabile `KICAD_CLI_PATH`, sul PATH oppure dove
è installato. FreeCAD **non** viene cercato sul PATH: si trova tramite la
variabile `FREECAD_CMD_PATH` (percorso completo di `freecadcmd.exe`) oppure dove
è installato. «Dove è installato» vuol dire le cartelle Programmi, la cartella
per utente `%LOCALAPPDATA%\Programs` (installazione «solo per l'utente
corrente») e qualunque cartella dichiarata dalla voce del programma in
Impostazioni > App: si trova anche in una cartella scelta a mano o su un altro
disco.

## Account AI e provider

L'analisi dei documenti è a pagamento e richiede una chiave API. Sono
supportati due provider, scelti dall'identificativo del modello:

- **OpenRouter** (identificativi `vendor/modello`, per esempio
  `anthropic/claude-opus-5`): una chiave per molti vendor; il costo di ogni
  chiamata è quello riportato da OpenRouter.
- **DeepSeek, API diretta** (identificativi `deepseek-api/...`): DeepSeek non
  riporta il costo, quindi ogni chiamata è contabilizzata come token × prezzi
  ufficiali di DeepSeek.

Il modello predefinito dipende da come si avvia il programma. **Dai
sorgenti** è `deepseek-api/deepseek-flash` (salvato nel database dei profili
`data/analysis_profiles.sqlite3`), quindi serve una chiave DeepSeek.
**Installato dall'MSI** è `anthropic/claude-opus-5` via OpenRouter
(l'installatore ricostruisce il database dal codice). Il modello si sceglie
sempre dall'interfaccia: quello predefinito in «Configurazione» → «Modello
AI...», e quello della sessione nel riquadro «Modello AI»; mai modificando
a mano il database.

**Configurazione → Account AI…** elenca ogni provider con l'origine della
chiave in uso (variabile d'ambiente, Gestore credenziali di Windows, file
`.env` o nessuna) e il saldo corrente, letto con gli endpoint gratuiti di
stato. Incolla una chiave (l'occhio nel campo, o Alt+F8, la mostra) e premi
**Verifica e salva**: la chiave viene verificata (nessuna chiamata a un modello,
nessun costo) e, solo se valida, resta nel Gestore credenziali di Windows del
tuo account (`KiCadGen/OpenRouter`, `KiCadGen/DeepSeek`), mai in un file né nel
database dei profili. Una chiave scritta in un file `.env` si sposta lì con
**Spostala in Windows**, che poi chiede se togliere la sua riga dal file.
**Rimuovi** cancella solo la voce del Gestore credenziali.

La chiave viene cercata in quest'ordine: variabile d'ambiente
(`OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`), Gestore credenziali, file `.env`
(quello del repository dai sorgenti; `%LOCALAPPDATA%\KiCadGen\.env` nel
programma installato). `.env.example` è il modello commentato.

Costi: ogni chiamata a pagamento viene aggiunta a `ai-costs.json` nella
cartella del progetto, divisa per provider; la finestra di analisi mostra il
costo dell'analisi in corso, il totale del progetto e il saldo del conto
(«Credito AI» nella scheda Progetto). Le risposte prese dalla cache locale
(`<progetto>/photo-cache`) non costano nulla e il log lo dice. Ogni comando che
spende lo dichiara nel suo suggerimento; revisione e rigenerazione del 3D sono
gratuite.

## Le schermate

### Pagina iniziale e progetti

![Pagina iniziale con i pulsanti Nuovo progetto e Apri progetto](docs/images/it-start.png)

Senza un progetto aperto la finestra mostra una pagina iniziale: **Nuovo
progetto…** (Ctrl+N), **Apri progetto…** (Ctrl+O) e l'elenco dei progetti
recenti (un clic ne riapre uno; il menu del tasto destro lo toglie
dall'elenco). Un progetto è una cartella nell'**area di lavoro**
(`Documents\KiCadGen`, «Documenti» in Esplora file, nel programma installato, `generated\` dai sorgenti; il
pulsante con la cartella accanto al campo ne sceglie un'altra). Il suo nome è
anche il nome del footprint, del simbolo e del modello STEP; **File → Rinomina
progetto…** (F2) rinomina insieme cartella e file.

### Menu

- **File**: nuovo, apri, rinomina, progetti recenti, esci.
- **Configurazione**: «Gestione tipologie e profili AI…» (tipologie di
  componente e loro prompt, nel catalogo SQLite
  `data/analysis_profiles.sqlite3`), «Modello AI…» (il modello AI unico con
  la sua sorgente, OpenRouter o DeepSeek, e una tabella con il modello di
  ogni passo dell'analisi: ogni passo segue il modello unico finché
  «Cambia…» non gliene assegna uno proprio; i prompt si modificano in
  «Gestione tipologie e profili AI…»), «Account
  AI…», «Opzioni di generazione…» (pin NC, sigle incise, pausa dopo
  l'inventario AI), «Archivio abbinamenti accettati…».
- **Strumenti**: apri cartella componente, i tre comandi KiCad (anche nella
  scheda KiCad), apri la cartella dati del programma e `config.json`.
- **?**: «Guida d'uso» (la guida HTML distribuita con il programma), «Apri
  cartella dei log», «Segnala un problema…», «Controlla aggiornamenti…»,
  «Licenze», «Informazioni su KiCadGen», «Scorciatoie da tastiera…».

### Schede e lingua

Sopra le schede, a destra, il selettore della lingua: italiano, inglese,
francese, tedesco (i testi vengono dallo stesso catalogo SQLite; le voci
mancanti ricadono sull'inglese). La scheda Progetto guida il lavoro in due
pagine, «1 · Documenti» e «2 · Montaggio e analisi»; un progetto aperto parte
dalla prima.

Le schede sono **Progetto** (Ctrl+1), **Simbolo** (Ctrl+2),
**Footprint** (Ctrl+3), **Modello STEP** (Ctrl+4), **KiCad** (Ctrl+5) ed
**Esportazioni** (Ctrl+6).

## Dati in ingresso

![Scheda Progetto, passo «Montaggio e analisi»](docs/images/it-project.png)

La scheda Progetto guida la preparazione in due passi, **Documenti** e
**Montaggio e analisi**, con **Continua** / **Indietro** (**Torna ai
progetti** nel primo passo salva e torna alla pagina iniziale). Il pannello
richiudibile **Dati del progetto** contiene nome e area di lavoro.

### Documenti e ruoli

**Aggiungi…** copia un file (PDF, PNG, JPG, WEBP, GIF) nella cartella `docs`
del progetto; l'originale non viene toccato. Ogni file ha una scheda in cui
spunti i ruoli che contiene:

| Ruolo | Contenuto |
|---|---|
| Pinout | numerazione e posizione dei contatti; il modello dice da che lato è visto il disegno e la specchiatura la fa il codice |
| Quote | il disegno quotato dall'alto: lunghezza e larghezza del corpo, fori, distanza fra le file |
| Alta risoluzione | una fotografia vera dall'alto: l'unico ruolo inviato al rilevatore dei componenti e alla calibrazione; solo immagini |
| Piazzole | le piazzole consigliate dal costruttore (land pattern) |
| Vista laterale | le altezze: corpo, componenti, spessore della scheda |
| Datasheet | il datasheet completo del costruttore; un PDF prende sempre questo ruolo da solo e l'estrazione vi cerca pinout, quote, piazzole e vista laterale |

Un file senza ruoli blocca l'analisi finché non ne spunti uno o lo rimuovi. I
pulsanti della scheda sostituiscono il file (mantenendo i ruoli), aprono
un'anteprima con zoom o tolgono la copia locale (recuperabile da
`docs/.history`). Un ruolo che nessun file fornisce è «non fornito»: il
modello lo sa e non lo sostituisce con altri file.

Le foto dall'alto vengono calibrate sulle quote della scheda, asse per asse.
Devono essere scattate dall'alto, quasi ortogonali, con il lato lungo della
scheda in orizzontale e il contorno distinguibile dallo sfondo; la
prospettiva non viene corretta, una foto inclinata viene rifiutata. Ogni
immagine viene ricodificata **senza metadati** (GPS, dispositivo) prima di
raggiungere un provider; un'immagine i cui metadati non si possono togliere
viene rifiutata, con l'invito a salvarla come JPEG o PNG.

### Tipologia e parametri manuali

**Tipologia componente** dice al modello che cosa sta leggendo:

- *Componente singolo a fori passanti (THT)* — piazzole con foro; il
  riquadro «Piazzole del componente THT» (Ø pad, Ø foro, «Rigenera
  footprint»);
- *Componente singolo SMD* — nessun foro, piazzole dal land pattern;
- *Scheda con componenti · connettori passanti* e *Scheda con componenti ·
  connettori castellated (mezzo foro)* — oltre al footprint parte
  l'inventario fotografico dei corpi montati.

Senza una tipologia l'analisi è bloccata. Per le schede, **Montaggio sulla
scheda principale** sceglie come il modulo sta sulla scheda ospitante
(saldatura diretta / piazzole del modulo; strip header con pad circolari o
quadrati, con diametri di pad e foro); **Mostra gli header nel modello STEP**
aggiunge i maschi sotto la scheda nel solo modello STEP (sulle castellated solo
sui contatti con foro passante). **Spessore PCB** mostra lo spessore con la
sua provenienza (dai documenti, stimato dall'AI, impostato da te;
«Ripristina» torna indietro).

I parametri del pin header (righe, colonne, passo, interasse, diametri di pad
e foro) e quelli castellated (corpo, piazzola, sporgenza, diametro del
semi-foro, spessore) sono dati del progetto con intervalli validati:
l'analisi li compila e la scheda Footprint modifica le piazzole
ospitanti. Un pin header inserito a mano senza analisi ha un footprint
corretto ma **nessun corpo 3D** (decisione dell'utente del 15/10/2026); chiede
comunque le parole chiave prima dell'installazione.

Il riquadro richiudibile **Strumenti AI** mostra rilevatore e modello in uso:

- **Rilevamento foto** (solo schede): *YOLO + rete SMD locale (v3)* (default
  dai sorgenti: la rete locale classifica i corpi tenuti e solo quelli che non
  risolve vanno all'AI), *YOLO locale + verifica AI* (default nel programma
  installato, che non include PyTorch), *AI (attuale)*, *Solo modello di
  visione (nessun rilevatore locale)*, *Solo YOLO locale (pretest, nessuna
  AI)*. La riga *Modello YOLO* apre un selettore che mostra, per ogni file di
  pesi, formato, dimensione, origine, licenza, classi e compatibilità; un
  checkpoint YOLO `.pt` esegue codice al caricamento, quindi viene controllato
  solo con «Verifica compatibilità». La riga *Modello rete SMD* apre un
  selettore distinto che mostra dimensione, data, SHA-256 e ciò che il
  checkpoint dichiara di sé (architettura, addestramento, classi, tipi di
  rotazione, soglia, metriche); legge il checkpoint con `weights_only=True`,
  quindi nessun codice del file viene eseguito, e non ha il pulsante «Verifica
  compatibilità». Vedi
  [docs/yolo-photo-workflow.md](docs/yolo-photo-workflow.md) e
  [docs/CLASSIFICATORE_SMD.md](docs/CLASSIFICATORE_SMD.md).
- **Modello AI**: il modello unico usato per documenti, foto e verifica; il
  pulsante accanto lo cambia solo per questa sessione (filtro per costo,
  sorgente OpenRouter o DeepSeek).

## Analisi

**Estrai parametri con AI** avvia l'analisi a pagamento. Una finestra di
avanzamento elenca le fasi e chi lavora in ciascuna — *Modello AI*, *Lettura
ritagli*, *Lettura sigle* (remote, a pagamento), *YOLO*, *Rete SMD locale*,
*OpenCV*, *KiCadGen (footprint 2D)*, *Libreria modelli STEP di KiCad*,
*Consolidati*, *FreeCAD* (locali) — con il costo dell'analisi; **Interrompi**
la ferma (una richiesta già inviata deve concludersi; non ne partono altre).
Il log AI (Ctrl+L) viene scritto in `analisi-ai.log` nella cartella del
progetto.

A lavoro finito la stessa finestra resta aperta con l'esito in evidenza,
l'elenco dei passi (fatti, saltati con il motivo, con avviso) e il costo
dell'analisi diviso per modello; **Chiudi**, Esc o Invio la chiudono. In una
finestra bassa il contenuto scorre e i pulsanti restano raggiungibili. Se la
generazione lascia pad con valori stimati la finestra lo dice in giallo e
offre **Apri il controllo del componente**, che porta al passo 1 della
scheda KiCad, dove quei pad sono elencati.

Che cosa succede, in ordine:

```mermaid
flowchart TD
    S(["Estrai parametri con AI"]) --> DOC["1 · Documenti<br/>quote, contatti, mappa dei pin,<br/>spessore della scheda con la provenienza"]
    DOC --> Q{"Scheda con<br/>componenti?"}
    Q -- "no: componente singolo THT/SMD" --> GEN
    Q -- sì --> CAS["2 · Contatti a mezzo foro<br/>conteggio AI contro tacche sulla foto,<br/>riconteggio solo dei lati contraddetti"]
    CAS --> YOLO["3 · Rilevatore locale<br/>YOLO propone i corpi"]
    YOLO --> REV1["Finestra di revisione · fase 1<br/>togli i falsi corpi, disegna i mancanti"]
    REV1 -- Annulla --> STOP(["Fermo prima di pagare"])
    REV1 -- OK --> INV["4 · Inventario AI<br/>una chiamata globale, poi ritagli ingranditi<br/>per i corpi che la rete SMD non ha risolto"]
    INV --> REV2["5 · Finestra di revisione · fase 2<br/>corpi riconciliati, lettura del rilevatore<br/>accanto a quella dell'AI"]
    REV2 --> GEN["6 · Generazione<br/>footprint, candidati dalla libreria KiCad,<br/>solido STEP con FreeCAD"]
```

1. **Documenti**: quote, contatti, mappa dei pin, spessore della scheda e
   loro provenienza. Una nuova analisi che scarterebbe nomi dei pin scritti da
   te lo chiede prima. I dubbi sull'orientamento del package (corpo che copre
   le piazzole, vista dal basso specchiata) vengono chiesti, mai risolti in
   silenzio. Passo e interasse del pin header restano distinti; un interasse
   non letto non posiziona fori, e una larghezza di piazzola pari al passo non
   è una misura.
2. **Contatti castellated**: l'AI conta i semi-fori già nella prima chiamata;
   la foto conta poi le tacche del contorno su ogni bordo. Un lato dichiarato
   su un bordo senza tacche viene escluso, un conteggio diverso viene
   ricontato dal modello sull'ingrandimento del bordo (solo i lati
   contraddetti) e sui lati confermati le piazzole vengono **misurate** sulla
   foto (registrate come «measured», mai al posto di una quota letta nei
   documenti).
3. **Rilevatore locale** (schede): YOLO propone i corpi sulla foto calibrata.
   La **finestra di revisione** si apre nella prima fase con le proposte del
   rilevatore: togli i rettangoli su scritte, fori o piazzole vuote, traccia
   quelli mancanti, poi OK manda avanti le proposte tenute; Annulla si ferma
   prima di pagare. Le proposte sono salvate in `photo-review/` e si riaprono
   gratis.
4. **Inventario AI**: una chiamata globale sull'intera scheda, poi — per i
   corpi che la rete SMD locale non ha risolto — ogni corpo viene riletto due
   volte dal suo ritaglio ingrandito con un questionario visivo; la classe la
   deriva il programma dalle osservazioni e si adotta solo ciò su cui le due
   letture concordano. Le contraddizioni con l'inventario vengono segnalate
   per la revisione. I corpi proposti dalla sola AI vengono confrontati con il
   rilevatore locale e partono esclusi finché non li tieni. Le misure stimate
   non vengono mai usate come misure.
5. **Pausa dopo l'inventario** (attiva per default, Configurazione → Opzioni
   di generazione…): la finestra di revisione si apre nella seconda fase con i
   corpi riconciliati, la lettura del rilevatore accanto a quella dell'AI (mai
   sovrascritta), il riquadro originale del rilevatore come fantasma
   tratteggiato, i marcatori delle righe con avvisi o con tipo non stabilito.
6. **Generazione**: footprint, modelli candidati dalla libreria KiCad (FreeCAD
   misura quelli non ancora in cache), solido STEP con FreeCAD.

### La finestra di revisione

Una sola finestra, due fasi. Barra: **Aggiungi componente** (R), **Elimina
selezionato** (Canc), **Lazo** (L), **Tieni o lascia** i corpi aggiunti dal
solo modello (T), **Copia formato** (incolla misure, altezza, tipologia,
package e modello KiCad su altri corpi), zoom, **Adatta foto** (F),
visibilità della foto (P: intera, attenuata, nascosta), dettagli, dubbi del
modello. Centro e lati si correggono trascinando il rettangolo e le sue
maniglie; la rotazione solo con il campo numerico «Rotazione» di
**Parametri…**, che apre una modale con tre sezioni di sola lettura (rilevatore
locale, AI, modello KiCad) e le correzioni modificabili, più **Scegli modello
KiCad…**. **Applica correzioni** salva; **Annulla** lascia tutto com'era. Più
tardi, dalla scheda Progetto, **Revisione componenti…** riapre gratis la fase
salvata e **Rilancia inventario AI (a pagamento)…** rifà solo l'inventario AI
sulle proposte salvate.

## Risultati

### Footprint

![Footprint con piazzole numerate, nomi dei pin e quote d'ingombro](docs/images/it-footprint.png)

Il disegno 2D in scala con quote e numeri dei pin, una griglia (1 mm o
0.1 in) con una sotto-griglia puntinata per i disegni, i colori dei layer di
KiCad e la camera conservata. L'anteprima è una **bozza** come il simbolo: i
testi Reference e Value si trascinano, i disegni si aggiungono dalla
tavolozza, le piazzole ospitanti si modificano («Footprint sulla scheda
ospitante»: saldatura diretta o strip header, diametri di pad e foro), con
annulla/ripeti; **Applica** scrive il `.kicad_mod`, **Annulla** scarta,
**Recupera bozza** ripristina una bozza non applicata dopo un crash
(`.footprint-draft.json` nel progetto). «Aggiorna solo il footprint» riscrive
il file dalla scelta di montaggio senza chiamare l'AI né ricostruire il 3D.

Nei footprint di un package i due lati del corpo sono **quote modificabili**:
doppio clic sulla quota, oppure clic destro → «Modifica quota…», e scrivi la
nuova misura (il corpo resta centrato, le piazzole restano dove sono, un solo
passo di annulla). Il contorno del corpo si sposta e si ridimensiona anche con
il mouse: otto maniglie, Maiusc per un ridimensionamento simmetrico, la
calamita della griglia, Esc per annullare il trascinamento. La tabella del
pinout elenca ogni piazzola del footprint, anche quelle senza nome.

### Simbolo

![Editor del simbolo con i 44 pin del modulo e la palette dei glifi](docs/images/it-symbol.png)

I numeri dei pin sono quelli delle piazzole del footprint e non si cambiano
nella tabella; nomi e tipi elettrici sì. L'editor sposta i pin liberamente
(punto di connessione sulla griglia da 0.1 in), li ruota, ridimensiona il
rettangolo, seleziona gruppi, allinea e distribuisce, aggiunge fili e glifi
dal catalogo, con annulla/ripeti, bozza recuperata dopo un crash e
**Applica** / **Annulla**. **Controlla simbolo** segnala nomi mancanti, testi
sovrapposti e tipi passivi non verificati; lo stesso controllo precede
l'esportazione. **Suggerisci tipi pin con AI** propone i tipi elettrici dai
documenti pinout o datasheet (a pagamento; le proposte hanno fonte e
motivazione e si scelgono una per una). **Applica** scrive anche
`<Nome>.kicad_sym` nella cartella del progetto, con il collegamento al
footprint `KiCadGen:<nome>`: è il file che la scheda KiCad controlla e
installa. **Esporta simbolo KiCad** salva una copia del simbolo applicato
dove scegli tu. I tipi
iniziali sono *passive*: verificali sul datasheet prima di affidarti all'ERC
di KiCad.

### Modello STEP

![Scheda Modello STEP con la vista 3D e il cubo di navigazione](docs/images/it-step-model.png)

Rotazione con il mouse, cubo di navigazione per le viste standard. Barra:
numeri dei pin (visibili dal lato dei piedini, un controllo pratico della
specchiatura), tabella pinout, inquadra, apri la cartella `3dshapes`,
**Rigenera modello STEP con queste annotazioni** (F5, gratuito), **Accetto, mi piace — ricorda questi
modelli…** (salva gli abbinamenti corpo/modello per le schede future),
**Copia formato**. **Modifica componenti…** (Ctrl+E, o tasto destro su un
corpo) modifica a mano nome, tipo, posizione, quote, rotazione, colore e
marcatura, anche senza la foto; il menu del tasto destro offre anche *Elimina
dal modello STEP (falso positivo)*, *Rimetti nel modello STEP*, *Ruota il solido*,
*Cambia modello KiCad…*.

**Scelta del modello STEP** mostra fino a cinque candidati della libreria
KiCad con le loro misure accanto al ritaglio della foto; l'anteprima è
orientata come montata, con rotazione manuale o automatica. Un abbinamento
dimensionale non è un'identità elettrica verificata: il rapporto distingue
`auto_matched` da `confirmed`. Dettagli:
[docs/interactive-kicad-models.md](docs/interactive-kicad-models.md).

Altezze dei corpi, contatti nascosti, pin 1 e polarità non si ricavano da una
foto dall'alto: restano da verificare.

### Cartella del progetto

```text
<Nome>/
├── <Nome>.pretty/<Nome>.kicad_mod
├── <Nome>.3dshapes/<Nome>.step, .wrl, .preview.json
├── <Nome>.kicad_sym                (scritto da «Applica» nella scheda Simbolo)
├── project_config.json             (il file del progetto: impostazioni, tabelle, annotazioni)
├── docs/                           (i tuoi documenti, .document-roles.json, .history/)
├── photo-cache/                    (risposte AI, per modello, prompt e pixel; senza chiavi)
├── photo-review/                   (proposte del rilevatore e revisioni salvate)
├── yolo-pretest/                   (photo-review/ e photo-cache/ di «Solo YOLO locale»)
├── kicad-model-candidates.json, kicad-model-choices.json
├── consolidated-matches.json       (confronto con gli abbinamenti accettati)
├── .header-model-reuse.json        (modello STEP degli header riusato, schede con header)
├── ai-costs.json, analisi-ai.log, freecad.log
└── .kicad-preview/                 (il progetto isolato di prova)
```

I file generati restano locali finché non li installi esplicitamente.

## La scheda KiCad

![Scheda KiCad: file pronti, metadati con i controlli KLC, verifica e installazione](docs/images/it-kicad.png)

La scheda è un percorso in **tre passi**, nell'ordine in cui si fanno:
**1 · Controllo del componente**, **2 · Guarda in KiCad (facoltativo)** e
**3 · Installa nella libreria**; fra il passo 1 e il passo 2 ci sono i metadati del
componente. Il pulsante **Guida**, in alto a destra, apre una procedura in tre
pagine: installa, aggiungi il simbolo allo schema, aggiorna il PCB.

```mermaid
flowchart TD
    F["File su disco:<br/>.kicad_mod · .kicad_sym · .step"] --> G{"File pronti? Nessun lavoro in corso,<br/>nessuna domanda aperta sul footprint,<br/>file corrispondenti ai parametri"}
    G -- no --> FIX["Rimedio indicato nel passo 1<br/>Applica ai file · Aggiorna il file del simbolo ·<br/>Rigenera o rimuovi il modello STEP"]
    FIX --> G
    G -- sì --> C["1 · Controllo del componente<br/>parte da solo, sola lettura"]
    C -- "errori: NON USARE" --> ROWS["Correggi le righe del passo 1"]
    ROWS --> G
    C -- "interrotto o non partito" --> AGAIN["Controlla di nuovo"]
    AGAIN --> C
    C -.->|facoltativo| P["2 · Apri in KiCad<br/>progetto isolato in .kicad-preview:<br/>Editor di schemi + PCB Editor,<br/>nessuna tua tabella di librerie toccata"]
    C -- "avvisi o tutto a posto,<br/>metadati obbligatori compilati" --> I{"3 · Installa nella libreria"}
    I -- "in un progetto KiCad<br/>(consigliato)" --> PRJ["KiCadGen.pretty + KiCadGen.3dshapes + KiCadGen.kicad_sym,<br/>fp-lib-table + sym-lib-table del progetto<br/>con ${KIPRJMOD}"]
    I -- "in ogni progetto<br/>di questo computer" --> GLB["gli stessi file in una cartella stabile,<br/>fp-lib-table + sym-lib-table globali,<br/>percorsi assoluti"]
    PRJ & GLB --> SAFE["Copia .kicadgen-backup, file temporaneo,<br/>ripristino se un passo fallisce"]
```

**1 · Controllo del componente** parte da solo quando la scheda mostra file
che nessun controllo ha ancora letto; non chiede nulla e non modifica la
configurazione di KiCad. Non parte prima che il componente abbia un
footprint, e aspetta — la riga in cima al passo dice perché e nomina il
rimedio, abilitato finché il blocco resta — finché:

- un lavoro (generazione, modello STEP, analisi) sta scrivendo i file;
- le posizioni dei pad sono state lasciate bloccate, o resta aperta una
  domanda sul footprint (disposizione dei pad, numerazione dei lati,
  interasse delle file, tipo di contatto, vista dei terminali);
- i file su disco non corrispondono ai parametri: una modifica applicata al
  footprint non ancora scritta (*Applica ai file*), un file del simbolo
  diverso dal simbolo applicato (*Aggiorna il file del simbolo*, accanto al
  simbolo nel passo 3), un modello STEP costruito su altre piazzole o
  annotazioni (il pulsante di rigenerazione nella barra della scheda Modello
  STEP, «Rigenera modello STEP con queste annotazioni»), oppure uno STEP
  vecchio che non si può ricostruire (*Rimuovi il modello STEP obsoleto*).

I comandi usano i file **applicati**: una bozza non applicata del footprint o
del simbolo non viene installata, non blocca e la segnala il controllo. Il
controllo legge i file generati e la corrispondenza pin–pad e, se
`kicad-cli` è disponibile, apre davvero footprint, simbolo e STEP con KiCad
CLI in una cartella temporanea (DRC ed ERC compresi). L'esito resta scritto
nel passo: un verdetto, una riga per ogni cosa da fare con il suo pulsante e
i controlli superati; **Controlla di nuovo**, **Interrompi** e **Copia
rapporto** agiscono su di esso. Non certifica pinout, misure o allineamento
visivo 3D; ERC e DRC restano sul progetto finale.

**Rapporto di verifica…**, nello stesso passo, salva il rapporto del
componente in tre file (`<nome>-verifica.json`, `.html` e `.pdf`) nella
cartella che scegli: i file consegnati con il loro SHA-256, l'esito del
controllo, la provenienza di ogni valore dei pad e del corpo, i documenti
letti, gli strumenti e i modelli AI usati, le immagini di simbolo e
footprint. È disponibile dopo un controllo completo dei file attuali. I
percorsi nel rapporto sono relativi alla cartella del progetto e non
nominano il computer, l'utente o una chiave; un valore che non viene da una
lettura resta segnato come da verificare. Una finestra mostra le fasi
(lettura, immagini, composizione, scrittura); **Interrompi** lo ferma
subito e, se la scrittura non è iniziata, non viene scritto nulla. Senza
KiCad CLI (niente immagini) o con il PDF non scrivibile il rapporto viene
salvato lo stesso e la finestra lo dice sulla fase che riguarda.

L'esito decide il passo 3:

- **errori** (verdetto *NON USARE*): l'installazione resta bloccata finché
  non li correggi;
- **avvisi**, o controlli che lo strumento non ha potuto eseguire perché
  KiCad CLI non è installato: puoi installare, e il passo 3 dice che cosa
  rivedere prima della produzione;
- **KiCad non ha letto tutti i file** che l'installazione copia (il
  footprint e, se esiste, il file del simbolo): KiCad CLI c'è, ma una
  lettura è stata saltata o interrotta, per esempio non ha risposto entro 60
  secondi. L'installazione resta bloccata finché *Controlla di nuovo* non
  porta a termine ogni lettura;
- lo **stesso errore di KiCad CLI in due controlli di fila**: ogni lettura
  di KiCad fallisce dalla parte dello strumento con la stessa causa in due
  controlli consecutivi — KiCad CLI non si avvia, si chiude ogni volta con lo
  stesso codice di uscita (anche un codice di crash), termina senza produrre
  alcun risultato, non risponde mai entro il tempo, rifiuta anche un file di
  prova valido (vedi sotto), oppure la cartella temporanea del controllo non è
  utilizzabile (antivirus, disco pieno, permessi); conta anche una
  combinazione fissa di queste cause. È una causa che dura, trattata come
  KiCad CLI non installato: puoi installare, e il passo 3 ne dice la causa.
  Nessuna causa che dura viene mai presunta quando KiCad CLI ha funzionato
  nello stesso controllo (una lettura riuscita, un DRC o un ERC eseguiti): le
  letture mancate riguardano allora i file, e vanno ripetute o sono un errore
  del componente (vedi sotto). Un errore interno del programma non conta mai
  come causa che dura;
- un controllo **fermato da un errore interno**: puoi installare solo se
  aveva già concluso ogni verifica che può bloccare il componente e che lo
  riguarda — con KiCad CLI la versione di KiCad; il file del footprint e i
  suoi pad (pad sovrapposti, collegamenti al modello STEP) e, quando ci sono
  terminali dichiarati, il loro passaggio nei fori; la corrispondenza pin–pad
  e la costruzione del simbolo; con KiCad CLI le letture di KiCad del
  footprint, del simbolo applicato e del file del simbolo installato, quando
  esiste, e il DRC dell'anteprima; la piedinatura del documento, quando
  esiste una lettura del documento; le funzioni dei contatti (NC, NO,
  comune), quando il simbolo dichiara dei contatti; quando c'è uno STEP,
  l'integrità del modello STEP e, con KiCad CLI, la sua importazione in
  KiCad. In quel caso il passo 3 dice che l'esito è incompleto; altrimenti
  l'installazione resta bloccata finché *Controlla di nuovo* non le conclude;
- un controllo **interrotto** con *Interrompi*, o che non è riuscito a
  partire: non vale come esito, e l'installazione resta bloccata finché
  *Controlla di nuovo* non lo ripete;
- **un file del componente è in uso da un altro programma**: il controllo è
  terminato, ma una verifica che serve all'installazione non si è potuta fare
  perché il file era aperto altrove. L'installazione resta bloccata: chiudi
  il programma che lo tiene aperto e usa *Controlla di nuovo*;
- un **controllo terminato senza concludere tutte le verifiche che servono**
  all'installazione (le righe saltate del passo 1 dicono quali):
  l'installazione resta bloccata finché *Controlla di nuovo* non le conclude;
- **tutto a posto**: *Installa nel progetto KiCad (consigliato)* è in
  evidenza.

Ogni scrittura dei file che l'installazione copia (una rigenerazione,
*Applica ai file*, l'*Applica* del simbolo) rende l'esito vecchio: i pulsanti
di installazione si spengono e il controllo riparte da solo. Quando KiCad
fallisce sul file del componente (lo rifiuta per due volte, si chiude anche
con un codice di crash, termina senza produrre nulla o non finisce mai di
leggerlo), il controllo gli fa leggere con lo stesso comando un piccolo file
di prova valido dello stesso tipo: se KiCad lo legge, il difetto è del
componente (errore). Un esempio è un nome che contiene `%`, che KiCad tratta
come un codice di formato e che lo fa chiudere a ogni lettura: per questo il
carattere non è ammesso nei nomi dei componenti. Se KiCad fallisce anche sul
file di prova, o la prova non si può fare, il problema è dello strumento di
controllo o del computer (l'installazione di KiCad, un antivirus, la
cartella temporanea) e non del componente, e la lettura risulta «non
eseguita».

**2 · Guarda in KiCad (facoltativo)**: **Apri in KiCad** crea un piccolo
progetto temporaneo nella cartella `.kicad-preview` del componente con il
footprint, il simbolo e una copia locale dello STEP, apre lo schema
nell'Editor di schemi e la scheda nel PCB Editor (Alt+3 per la vista 3D) e
mostra un'immagine 3D generata da KiCad. Scrive solo le proprie tabelle di
librerie di una riga con `${KIPRJMOD}` dentro `.kicad-preview`: **nessuna tua
tabella di librerie viene toccata** e non installa nulla.

**3 · Installa nella libreria**: una frase dice che cosa puoi fare adesso, e
**Cosa viene installato:** elenca footprint, simbolo elettrico e modello STEP
con il loro stato.

| Comando | Che cosa scrive |
|---|---|
| **Installa nel progetto KiCad (consigliato)** | crea o aggiorna `KiCadGen.pretty` (i footprint), `KiCadGen.3dshapes` (i modelli STEP/WRL) e `KiCadGen.kicad_sym` (i simboli) nel progetto KiCad scelto e registra le librerie dei footprint e dei simboli nella `fp-lib-table` e nella `sym-lib-table` di quel progetto con percorsi `${KIPRJMOD}`, così il progetto resta portabile |
| **Installa come libreria globale** | copia gli stessi file in una cartella stabile scelta da te e registra `KiCadGen.pretty` e `KiCadGen.kicad_sym` nella `fp-lib-table` e nella `sym-lib-table` globali per utente del KiCad installato (trovate tramite `kicad-cli version`), con percorsi assoluti. KiCad crea le tabelle globali al primo avvio: finché non esistono l'installazione viene rifiutata — avvia KiCad una volta, completa la configurazione iniziale delle librerie e riprova |

Anche il **simbolo** viene installato: è aggiunto alla libreria condivisa
`KiCadGen.kicad_sym` (gli altri simboli restano, uno con lo stesso nome viene
sostituito dopo una conferma) e punta già al suo footprint
`KiCadGen:<nome>`. Senza file del simbolo l'installazione porta solo
footprint e modello STEP, e il rapporto dice di premere *Applica* nella
scheda Simbolo. Senza modello STEP (per esempio su un computer
senza FreeCAD) la prova e le due installazioni funzionano lo stesso dopo una
conferma: il footprint arriva in KiCad senza vista 3D e `KiCadGen.3dshapes`
non viene creato.

Vengono sostituiti solo i file del componente corrente, dopo conferma
esplicita; gli altri componenti e le altre righe della tabella sono
preservati. Prima di cambiare una tabella il programma conserva
`<tabella>.kicadgen-backup` (a rotazione), scrive su un file di appoggio e
annulla tutto ciò che ha toccato se un passo fallisce. Una tabella non UTF-8
o una scrittura rifiutata dal sistema viene segnalata con il percorso reale.

Altre domande, fatte solo quando servono e prima di scrivere qualunque cosa:

- **Libreria KiCadGen già registrata**: installando nel progetto, una tabella
  globale (dei footprint o dei simboli) ha già una libreria `KiCadGen` in
  un'altra posizione. In quel progetto KiCad usa la libreria del progetto e
  non trova più i footprint o i simboli della libreria globale con lo stesso
  nome.
- **Progetto aperto in KiCad**: i file di blocco di KiCad
  (`~<nome>.kicad_pro.lck` e simili) dicono che il progetto è aperto. KiCad
  vede la nuova libreria solo dopo averlo riaperto: chiudilo prima, senza
  salvare le impostazioni delle librerie.
- Un KiCad più vecchio della **10.0** non sa leggere i file generati:
  l'installazione globale viene rifiutata e nulla cambia.

Se un file era tenuto aperto (per esempio da un antivirus), nella
destinazione può restare una cartella temporanea `.kicadgen-rollback-…`:
contiene solo copie dei file precedenti e una prossima installazione la
elimina dopo un giorno (oppure cancellala tu). Uno storico delle esportazioni
illeggibile (`kicad_exports.json`) viene spostato da parte come
`kicad_exports.json.corrupt-<data-ora>` e ne viene iniziato uno nuovo, così
nessuna registrazione si perde in silenzio.

**Metadati del componente** (fra il passo 1 e il passo 2, chiuso per default; il riquadro
si apre da solo quando è ciò che blocca): designatore di riferimento (solo
lettere; la proposta in grigio conta come compilata), descrizione, parole
chiave, datasheet (URL o file), filtri footprint. Designatore, descrizione,
parole chiave e datasheet sono **obbligatori** prima dell'installazione.
L'elenco **Controlli KiCad (KLC)** si aggiorna mentre scrivi (⛔ errore,
⚠ avviso) e **Applica ai file** scrive i valori nel footprint e nel simbolo.

**Apri cartella componente** apre la cartella con footprint, modello STEP e
documenti. La scheda **Esportazioni** conserva lo storico di ogni
installazione ed esportazione del simbolo fatta da questo computer
(componente, tipo, destinazione, data).

## Log, problemi, aggiornamenti

| File | Dove | Contenuto |
|---|---|---|
| `analisi-ai.log` | cartella del progetto | il diario dell'analisi: passi, modelli, costi, avvisi |
| `freecad.log` | cartella del progetto | l'uscita di FreeCAD durante la costruzione del 3D |
| `crash-reports/` | `%LOCALAPPDATA%\KiCadGen\logs` (installato) | un file per ogni errore imprevisto: versione, sistema, traccia; restano solo i 20 più recenti |

**? → Segnala un problema…** apre una nuova segnalazione GitHub precompilata
con le sole versioni e apre la cartella dei log: alleghi tu ciò che vuoi dopo
averlo letto. **? → Controlla aggiornamenti…** confronta questa versione con
l'ultima release su GitHub, solo quando lo chiedi. L'unica chiamata di rete
fatta all'avvio legge il saldo del fornitore AI (OpenRouter o DeepSeek) di cui
è configurata la chiave API; senza chiave non parte nulla. Nessun'altra
chiamata all'avvio.

## Limiti ed euristiche note

- L'AI può sbagliare: controlla sempre le anteprime prima di usare un
  risultato.
- Le altezze da una sola foto dall'alto sono stime; lo è anche uno spessore
  della scheda non quotato nei documenti (si usa il valore standard e lo si
  scrive nel log).
- L'inventario fotografico può perdere corpi o tenere non-corpi; per questo
  esistono la revisione e «Modifica componenti…». Il numero di corpi trovati
  non misura la precisione.
- Il conteggio delle tacche dei contatti castellated conta solo i semi-fori
  aperti; una serie che tocca l'estremità del bordo dà un limite inferiore,
  non un conteggio.
- Il dubbio sull'orientamento dei package si basa sull'assunto IPC «larghezza
  della piazzola ≈ larghezza del piedino»; una piazzola letta esattamente sul
  bordo del corpo può dare un falso dubbio e un TSSOP trasposto non è
  rilevabile.
- L'abbinamento con la libreria KiCad confronta misure (tolleranza 30 %, al
  massimo 64 candidati misurati per ricerca): una corrispondenza dimensionale
  non è un'identità.
- Documenti, fotografie, modelli generati e librerie di terze parti possono
  avere copyright o limiti d'uso propri.

## Struttura del repository

```text
main.py                          avvio della GUI (usa la .venv se presente)
kicadgen/core/                   modelli dati KiCad e scrittura S-expression
kicadgen/generators/             generatori di footprint e simbolo
kicadgen/cad3d/                  orchestrazione FreeCAD, abbinamento modelli KiCad
kicadgen/services/               provider AI, profili, documenti, pipeline foto, libreria KiCad
kicadgen/gui/                    interfaccia Qt, anteprime, help/guida.html
data/analysis_profiles.sqlite3   catalogo profili e traduzioni (versionato)
docs/                            documentazione per utenti e manutentori
examples/, tools/                esempi da riga di comando e strumenti di manutenzione
packaging/, scripts/             spec PyInstaller, sorgente WiX, script di build e rilascio
tests/                           test di regressione e GUI
```

Come i pacchetti dipendono l'uno dall'altro (una freccia vuol dire «usa»):

```mermaid
flowchart TD
    MAIN["main.py"] --> GUI["kicadgen/gui<br/>finestra Qt, anteprime, editor"]
    GUI --> SRV["kicadgen/services<br/>provider AI, pipeline foto,<br/>profili, libreria KiCad"]
    GUI --> GENS["kicadgen/generators<br/>footprint e simbolo"]
    GUI --> CAD["kicadgen/cad3d<br/>orchestrazione FreeCAD,<br/>abbinamento modelli KiCad"]
    SRV --> GENS
    SRV --> CAD
    GENS --> CORE["kicadgen/core<br/>modelli dati KiCad,<br/>scrittura S-expression"]
    CAD --> GENS
    CAD --> CORE
    CAD -. "gira in un processo separato" .-> FC[("FreeCAD<br/>freecadcmd")]
    SRV -. "controlli in sola lettura" .-> KC[("KiCad<br/>kicad-cli")]
    SRV -. "HTTPS, a pagamento" .-> API[("OpenRouter /<br/>DeepSeek")]
```

Il diagramma mostra solo la direzione principale: ogni pacchetto usa anche
`kicadgen/services/messages.py` per i messaggi tradotti.

## Test

```powershell
.venv/Scripts/python.exe tools/run_test_halves.py both
```

La suite è ampia (oltre undicimila test; il conteggio aggiornato è in
`HANDOFF.md`) e gira in due metà, ciascuna nel proprio processo, sia in
locale sia in CI, perché un processo unico può morire con un crash nativo
Qt/VTK. Per i file toccati da una modifica, lanciali direttamente:
`.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp=.venv/pytest-work/focused tests/test_<area>.py`.
Dentro il repository la cartella di lavoro dei test sta solo in un posto
fisso di `.venv/pytest-work` (`full-1`/`full-2`, usati da soli dallo script delle due
metà, `focused`, `agent-1` .. `agent-8`): pytest svuota il posto all'inizio
di ogni corsa, quindi non si accumula nulla; i test rifiutano ogni altra
cartella (e, fuori dai posti fissi, una cartella esistente con dei file che
non sia una loro cartella di lavoro). `tools/clean_test_temp.py` elenca le cartelle di
lavoro rimaste altrove in `.venv` e in `.venv/pytest-work`; `--yes` cancella
solo quelle con il file marcatore della suite ed elenca le altre da
togliere a mano.

## Licenza

Il codice sorgente e la documentazione di KiCadGen sono distribuiti con la
**GNU Affero General Public License v3.0** (`LICENSE`).
Copyright (c) 2026 Mirko Ugolini.

Fino al 25/09/2026 il progetto era MIT. È passato ad AGPL-3.0 perché usa
Ultralytics (AGPL-3.0) per i modelli YOLO `.pt` e perché i pesi YOLO usati
dichiarano AGPL-3.0.

I pesi dei modelli YOLO e il dataset di addestramento **hanno licenze proprie,
che possono essere diverse da quella del codice**. Sono elencati uno per uno in
`THIRD_PARTY_NOTICES.md`, insieme alle dipendenze Python:

- nel repository non ci sono pesi né le loro cartelle: `models/yolo/` per i
  rilevatori e `models/smd/` per la rete SMD si creano quando aggiungi i file
  (Git ignora i file di pesi `.pt` e `.onnx`). I checkpoint usati
  nello sviluppo dichiarano AGPL-3.0 nei metadati. Il modello ONNX di base è
  ridistribuito come AGPL-3.0 (MIT nella model card, AGPL-3.0 nei metadati:
  vale la più restrittiva);
- il modello YOLO26 Large è addestrato sul
  [dataset CompDetect](https://universe.roboflow.com/dataset-lmrsw/compdetect),
  con licenza [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); il
  YOLOv8m sul dataset
  [Detecting the PCB object](https://universe.roboflow.com/arshiasbn-4s0xh/detecting-the-pcb-object)
  di Arshiasbn, con licenza MIT. Il
  dataset è stato esportato da Roboflow per l'addestramento; le elaborazioni
  applicate davvero (ridimensionamento, aumentazione, conversione, filtri,
  modifiche alle classi) **vanno registrate** in `THIRD_PARTY_NOTICES.md` e
  sono ancora da registrare. Il dataset non è ridistribuito qui e i suoi
  autori non avallano questo progetto;
- **dove prendere i modelli.** Il setup Windows li contiene già. Dai
  sorgenti, i pesi ONNX (i quattro rilevatori e la rete SMD) sono allegati
  della release permanente
  [models](https://github.com/MirkoUgoliniDev/KiCad-ComponentGenerator/releases/tag/models)
  di GitHub: esegui `python tools/fetch_model_weights.py` dalla radice del
  repository e i file finiscono in `models/yolo/` e `models/smd/`, ciascuno
  verificato con lo SHA-256 di `packaging/model-weights.json`; oppure
  scaricali a mano da quella pagina nelle stesse cartelle. Sono ridistribuiti
  con licenza AGPL-3.0, quella dichiarata in `THIRD_PARTY_NOTICES.md`. I
  checkpoint `.pt` non sono pubblicati;
- FreeCAD e KiCad sono programmi separati, con licenze proprie, e non sono
  inclusi;
- l'installer Windows include anche il runtime CPython, le librerie Qt 6,
  PyQt6 e la libreria FFmpeg distribuita con OpenCV, ognuno con la propria
  licenza (PSF-2.0, LGPL-3.0, GPL-3.0, LGPL-2.1); i loro file di licenza sono
  copiati nella cartella `_internal\licenses` del programma installato e
  `THIRD_PARTY_NOTICES.md` li elenca con le sorgenti a monte.

Footprint e modelli STEP generati, datasheet e foto forniti dall'utente possono
avere licenze o limiti d'uso propri, da verificare. Questa sezione non afferma
che un uso, commerciale o no, sia consentito oltre quanto dicono le singole
licenze.
