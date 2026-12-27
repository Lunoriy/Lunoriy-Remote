//! The connection of Lunoriy Remote. The app starts this program and talks to it through stdin and stdout:
//! length (4 bytes, big endian), kind (0: JSON, 1: video), content. A video message is the id of the other computer and the data.
//! What a peer may see or do is decided in the app, this only carries messages between computers that know each other.
use anyhow::{Context, Result, bail};
use data_encoding::BASE32_NOPAD;
use iroh::{
    Endpoint, EndpointId, SecretKey,
    endpoint::{Connection, QuicTransportConfig, RecvStream, SendStream, presets},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap},
    io::{Read, Write},
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    sync::{Arc, Mutex, MutexGuard},
    time::{Duration, Instant, SystemTime},
};
use tokio::{sync::{Semaphore, mpsc}, time::{sleep, timeout}};

const TALK: &[u8] = b"lunoriy-remote/talk/1";
const PAIR: &[u8] = b"lunoriy-remote/pair/1";
const DAY: u64 = 86400;
const MESSAGE: usize = 64 << 10;
const FRAME: usize = 8 << 20;

#[derive(Serialize, Deserialize)]
struct Invite { token: String, until: u64, used: Option<String> }
#[derive(Serialize, Deserialize)]
struct State { name: String, peers: BTreeMap<String, String>, invite: Option<Invite> }
struct Live { conn: Connection, talk: mpsc::Sender<Value>, video: mpsc::Sender<Vec<u8>> }

struct App {
    dir: PathBuf,
    ep: Endpoint,
    st: Mutex<State>,
    live: Mutex<HashMap<String, Live>>,
    dialing: Mutex<HashMap<String, (Instant, u64, bool)>>,
    out: mpsc::Sender<(u8, Vec<u8>)>,
}

fn now() -> u64 { SystemTime::now().duration_since(SystemTime::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0) }
fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> { m.lock().unwrap_or_else(|e| e.into_inner()) }
fn clean(name: &str) -> String {
    let n: String = name.chars().filter(|c| !c.is_control()).take(40).collect();
    if n.trim().is_empty() { "Unknown".into() } else { n.trim().into() }
}
fn random<const N: usize>() -> Result<[u8; N]> {
    let mut b = [0; N];
    getrandom::fill(&mut b).map_err(|e| anyhow::anyhow!("no random numbers: {e}"))?;
    Ok(b)
}
fn write_private(p: &Path, data: &[u8]) -> Result<()> {
    let tmp = p.with_extension("new");
    let mut f = std::fs::OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).open(&tmp)?;
    f.write_all(data)?;
    f.sync_all()?;
    Ok(std::fs::rename(tmp, p)?)
}
fn encode(id: &EndpointId, token: &[u8]) -> String {
    format!("remote-{}", BASE32_NOPAD.encode(&[id.as_bytes().as_slice(), token].concat()).to_lowercase())
}
fn decode(code: &str) -> Option<(EndpointId, String)> {
    let c: String = code.split_whitespace().collect::<String>().to_uppercase();
    let b = BASE32_NOPAD.decode(c.strip_prefix("REMOTE-")?.as_bytes()).ok().filter(|b| b.len() == 48)?;
    Some((EndpointId::from_bytes(b[..32].try_into().ok()?).ok()?, BASE32_NOPAD.encode(&b[32..])))
}
async fn put(s: &mut SendStream, b: &[u8]) -> Result<()> {
    s.write_all(&(b.len() as u32).to_be_bytes()).await?;
    Ok(s.write_all(b).await?)
}
async fn get(r: &mut RecvStream, max: usize) -> Result<Vec<u8>> {
    let mut n = [0; 4];
    r.read_exact(&mut n).await?;
    let n = u32::from_be_bytes(n) as usize;
    if n > max { bail!("message too long"); }
    let mut b = vec![0; n];
    r.read_exact(&mut b).await?;
    Ok(b)
}
async fn put_json(s: &mut SendStream, v: &Value) -> Result<()> { put(s, v.to_string().as_bytes()).await }
async fn get_json(r: &mut RecvStream) -> Result<Value> { Ok(serde_json::from_slice(&get(r, MESSAGE).await?)?) }

impl App {
    fn me(&self) -> String { self.ep.id().to_string() }
    fn save(&self) -> Result<()> {
        let st = lock(&self.st);
        write_private(&self.dir.join("state.json"), &serde_json::to_vec(&*st)?)
    }
    async fn tell(&self, v: Value) { let _ = self.out.send((0, v.to_string().into_bytes())).await; }
    async fn show(&self) {
        let v = {
            let live: Vec<String> = lock(&self.live).keys().cloned().collect();
            let st = lock(&self.st);
            json!({"ev": "state", "name": st.name, "online": !self.ep.addr().addrs.is_empty(),
                   "peers": st.peers.iter().map(|(id, n)| json!({"id": id, "name": n, "online": live.contains(id)})).collect::<Vec<_>>()})
        };
        self.tell(v).await;
    }

    fn invite(&self) -> Result<String> {
        let token = {
            let mut st = lock(&self.st);
            if !st.invite.as_ref().is_some_and(|i| i.used.is_none() && i.until > now() + DAY / 2) {
                st.invite = Some(Invite { token: BASE32_NOPAD.encode(&random::<16>()?), until: now() + DAY, used: None });
            }
            BASE32_NOPAD.decode(st.invite.as_ref().unwrap().token.as_bytes())?
        };
        self.save()?;
        Ok(encode(&self.ep.id(), &token))
    }

    async fn join(&self, code: &str) -> Result<String> {
        let (id, token) = decode(code).context("This code is not complete. Copy all of it, from remote- to the end.")?;
        if id == self.ep.id() { bail!("This is your own code. Send it to the other person."); }
        let conn = timeout(Duration::from_secs(25), self.ep.connect(id, PAIR)).await.ok().and_then(|r| r.ok())
            .context("The other computer does not answer. Lunoriy Remote must be open there and both need internet.")?;
        let talk = async {
            let (mut s, mut r) = conn.open_bi().await?;
            let name = lock(&self.st).name.clone();
            put_json(&mut s, &json!({"token": token, "name": name})).await?;
            s.finish()?;
            get_json(&mut r).await
        };
        let w = timeout(Duration::from_secs(15), talk).await.context("The other computer does not answer.")??;
        conn.close(0u32.into(), b"done");
        if w["ok"] != true { bail!("This code was already used or is older than a day. Ask for a new one."); }
        let name = clean(w["name"].as_str().unwrap_or(""));
        self.add(&id.to_string(), &name).await?;
        Ok(name)
    }

    async fn add(&self, id: &str, name: &str) -> Result<()> {
        lock(&self.st).peers.insert(id.into(), name.into());
        lock(&self.dialing).remove(id);
        self.save()?;
        self.show().await;
        Ok(())
    }

    async fn paired(&self, conn: Connection) -> Result<()> {
        let id = conn.remote_id().to_string();
        let (mut s, mut r) = conn.accept_bi().await?;
        let h = get_json(&mut r).await?;
        let ok = {
            let mut st = lock(&self.st);
            match &mut st.invite {
                Some(i) if h["token"] == i.token.as_str() && i.until > now() && i.used.as_ref().is_none_or(|u| *u == id) => { i.used = Some(id.clone()); true }
                _ => false,
            }
        };
        if ok { self.add(&id, &clean(h["name"].as_str().unwrap_or(""))).await?; }
        let name = if ok { lock(&self.st).name.clone() } else { String::new() };
        put_json(&mut s, &json!({"ok": ok, "name": name})).await?;
        s.finish()?;
        conn.closed().await;
        Ok(())
    }

    async fn accept(self: Arc<Self>) {
        let room = Arc::new(Semaphore::new(32));
        while let Some(inc) = self.ep.accept().await {
            let Ok(permit) = room.clone().try_acquire_owned() else { inc.refuse(); continue };
            let app = self.clone();
            tokio::spawn(async move {
                let _permit = permit;
                let Ok(Ok(conn)) = timeout(Duration::from_secs(15), async { anyhow::Ok(inc.accept()?.await?) }).await else { return };
                let id = conn.remote_id().to_string();
                if conn.alpn() == PAIR {
                    let _ = timeout(Duration::from_secs(20), app.paired(conn)).await;
                } else if lock(&app.st).peers.contains_key(&id) {
                    app.session(conn, id, false).await;
                } else {
                    conn.close(1u32.into(), b"unknown");
                }
            });
        }
    }

    /// Of two computers only the one with the smaller id calls, so there is one connection.
    async fn dial(self: Arc<Self>) {
        loop {
            let me = self.me();
            let ids: Vec<String> = lock(&self.st).peers.keys().filter(|p| **p > me).cloned().collect();
            for id in ids {
                if lock(&self.live).contains_key(&id) { continue; }
                {
                    let mut d = lock(&self.dialing);
                    let e = d.entry(id.clone()).or_insert((Instant::now(), 0, false));
                    if e.2 || e.0 > Instant::now() { continue; }
                    e.2 = true;
                }
                let app = self.clone();
                tokio::spawn(async move {
                    let conn = match id.parse::<EndpointId>() {
                        Ok(p) => timeout(Duration::from_secs(10), app.ep.connect(p, TALK)).await.ok().and_then(|r| r.ok()),
                        Err(_) => None,
                    };
                    let begun = Instant::now();
                    if let Some(c) = conn { app.clone().session(c, id.clone(), true).await; }
                    let mut d = lock(&app.dialing);
                    let tries = if begun.elapsed() > Duration::from_secs(10) { 0 } else { d.get(&id).map_or(0, |e| e.1) + 1 };
                    d.insert(id, (Instant::now() + Duration::from_secs((tries * 2).clamp(1, 10)), tries, false));
                });
            }
            sleep(Duration::from_millis(500)).await;
        }
    }

    async fn session(self: Arc<Self>, conn: Connection, id: String, caller: bool) {
        let ((talk, talk_rx), (video, video_rx)) = (mpsc::channel(256), mpsc::channel(8));
        let (mine, old) = (conn.stable_id(), lock(&self.live).insert(id.clone(), Live { conn: conn.clone(), talk, video }));
        if let Some(old) = old {
            old.conn.close(3u32.into(), b"newer");
            self.tell(json!({"ev": "down", "id": id})).await;
        }
        self.show().await;
        let _ = self.talk(&conn, &id, caller, talk_rx, video_rx).await;
        conn.close(0u32.into(), b"bye");
        let last = {
            let mut live = lock(&self.live);
            let last = live.get(&id).is_some_and(|l| l.conn.stable_id() == mine);
            if last { live.remove(&id); }
            last
        };
        if last {
            self.tell(json!({"ev": "down", "id": id})).await;
            self.show().await;
        }
    }

    async fn talk(&self, conn: &Connection, id: &str, caller: bool, mut talk: mpsc::Receiver<Value>, mut video: mpsc::Receiver<Vec<u8>>) -> Result<()> {
        let (mut s, mut r) = if caller { conn.open_bi().await? } else { timeout(Duration::from_secs(20), conn.accept_bi()).await?? };
        s.set_priority(10)?; // mouse and keys go before the picture
        let name = lock(&self.st).name.clone();
        put_json(&mut s, &json!({"name": name})).await?;
        let say = async {
            while let Some(v) = talk.recv().await { put_json(&mut s, &v).await?; }
            anyhow::Ok(())
        };
        let hear = async {
            loop {
                let v = get_json(&mut r).await?;
                if let Some(n) = v["name"].as_str() {
                    let n = clean(n);
                    let new = lock(&self.st).peers.get_mut(id).is_some_and(|p| std::mem::replace(p, n.clone()) != n);
                    if new { self.save()?; self.show().await; }
                }
                if !v["m"].is_null() {
                    let how = conn.paths().iter().find(|p| p.is_selected()).map(|p| p.is_ip());
                    self.tell(json!({"ev": "msg", "id": id, "m": v["m"], "direct": how})).await;
                }
            }
            #[allow(unreachable_code)]
            anyhow::Ok(())
        };
        let send = async {
            let mut to: Option<SendStream> = None;
            while let Some(f) = video.recv().await {
                if f.is_empty() { // the end of one transmission: nothing old may still arrive
                    if let Some(mut t) = to.take() { let _ = t.reset(0u32.into()); }
                    continue;
                }
                if to.is_none() { to = Some(conn.open_uni().await?); }
                if put(to.as_mut().unwrap(), &f).await.is_err() { to = None; }
            }
            anyhow::Ok(())
        };
        let watch = async {
            loop {
                let mut v = conn.accept_uni().await?;
                while let Ok(f) = get(&mut v, FRAME).await {
                    self.out.send((1, [id.as_bytes(), &f].concat())).await?;
                }
            }
            #[allow(unreachable_code)]
            anyhow::Ok(())
        };
        tokio::select! { x = say => x, x = hear => x, x = send => x, x = watch => x, _ = conn.closed() => Ok(()) }
    }

    async fn order(self: Arc<Self>, q: Value) {
        let (id, arg) = (q["id"].as_str().unwrap_or("").to_string(), q["arg"].as_str().unwrap_or("").trim().to_string());
        let answer = match q["cmd"].as_str().unwrap_or("") {
            "invite" => self.invite().map(|c| json!({"code": c})),
            "join" => self.join(&arg).await.map(|n| json!({"name": n})),
            "name" if !arg.is_empty() => {
                lock(&self.st).name = clean(&arg);
                let name = clean(&arg);
                let all: Vec<_> = lock(&self.live).values().map(|l| l.talk.clone()).collect();
                for t in all { let _ = t.try_send(json!({"name": name})); }
                self.save().map(|_| json!({}))
            }
            "remove" => {
                lock(&self.st).peers.remove(&id);
                if let Some(l) = lock(&self.live).get(&id) { l.conn.close(1u32.into(), b"removed"); }
                self.save().map(|_| json!({}))
            }
            _ => Err(anyhow::anyhow!("not possible")),
        };
        let mut a = answer.unwrap_or_else(|e| json!({"error": format!("{e:#}")}));
        a["ev"] = "answer".into();
        a["n"] = q["n"].clone();
        self.tell(a).await;
        self.show().await;
    }
}

#[tokio::main]
async fn main() -> Result<()> {
    let dir = PathBuf::from(std::env::args_os().nth(1).context("started by the app: lunoriy-remote-core <folder>")?);
    std::fs::create_dir_all(&dir)?;
    std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o700))?;
    let (keyfile, statefile) = (dir.join("key"), dir.join("state.json"));
    let key: [u8; 32] = match std::fs::read(&keyfile) {
        Ok(k) => k.try_into().ok().context("the key file is damaged")?,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => { let k = random()?; write_private(&keyfile, &k)?; k }
        Err(e) => return Err(e.into()),
    };
    let st: State = match std::fs::read(&statefile) {
        Ok(b) => serde_json::from_slice(&b).context("state.json is damaged")?,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => State { name: clean(&std::env::var("USER").unwrap_or_default()), peers: BTreeMap::new(), invite: None },
        Err(e) => return Err(e.into()),
    };
    let quic = QuicTransportConfig::builder().keep_alive_interval(Duration::from_secs(2)).max_idle_timeout(Some(Duration::from_secs(8).try_into()?)).build();
    let ep = Endpoint::builder(presets::N0).secret_key(SecretKey::from_bytes(&key)).alpns(vec![TALK.to_vec(), PAIR.to_vec()]).transport_config(quic).bind().await?;

    let (out, mut out_rx) = mpsc::channel::<(u8, Vec<u8>)>(16);
    std::thread::spawn(move || {
        let mut o = std::io::stdout().lock();
        while let Some((kind, b)) = out_rx.blocking_recv() {
            let head = [&(b.len() as u32).to_be_bytes()[..], &[kind]].concat();
            if o.write_all(&head).and_then(|_| o.write_all(&b)).and_then(|_| o.flush()).is_err() { std::process::exit(0); }
        }
    });
    let (inn, mut inn_rx) = mpsc::channel::<(u8, Vec<u8>)>(16);
    std::thread::spawn(move || {
        let mut i = std::io::stdin().lock();
        let mut h = [0; 5];
        while i.read_exact(&mut h).is_ok() {
            let mut b = vec![0; u32::from_be_bytes(h[..4].try_into().unwrap()) as usize];
            if i.read_exact(&mut b).is_err() || inn.blocking_send((h[4], b)).is_err() { break; }
        }
    });
    let app = Arc::new(App { dir, ep, st: Mutex::new(st), live: Default::default(), dialing: Default::default(), out });
    app.save()?;
    app.show().await;
    tokio::spawn(app.clone().accept());
    tokio::spawn(app.clone().dial());
    let a = app.clone();
    tokio::spawn(async move { a.ep.online().await; a.show().await; });

    while let Some((kind, b)) = inn_rx.recv().await {
        if kind == 1 && b.len() >= 64 {
            let to = std::str::from_utf8(&b[..64]).ok().and_then(|id| lock(&app.live).get(id).map(|l| l.video.clone()));
            if let Some(v) = to { let _ = timeout(Duration::from_secs(2), v.send(b[64..].to_vec())).await; }
        } else if let Ok(q) = serde_json::from_slice::<Value>(&b) {
            if q["cmd"] == "say" {
                let to = q["id"].as_str().and_then(|id| lock(&app.live).get(id).map(|l| l.talk.clone()));
                if let Some(t) = to { let _ = t.try_send(json!({"m": q["m"]})); }
            } else {
                tokio::spawn(app.clone().order(q));
            }
        }
    }
    let _ = timeout(Duration::from_secs(2), app.ep.close()).await; // the app has ended
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn codes() {
        let id = SecretKey::from_bytes(&[7; 32]).public();
        let c = encode(&id, &[9; 16]);
        assert_eq!(decode(&format!(" {c}\n")).unwrap(), (id, BASE32_NOPAD.encode(&[9; 16])));
        for bad in ["", "remote-", "remote-abc", &c[..c.len() - 2], &c[7..]] { assert!(decode(bad).is_none(), "{bad}"); }
    }
}
