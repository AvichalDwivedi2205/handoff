use anyhow::{Context, Result, bail, ensure};
use crypto_box::{
    PublicKey, SalsaBox, SecretKey,
    aead::{Aead, AeadCore, OsRng},
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    cell::{RefCell, RefMut},
    time::{SystemTime, UNIX_EPOCH},
};
use uuid::Uuid;

pub const MAX_FILE: usize = 128 * 1024;
pub const MAX_FRAME: usize = 768 * 1024;
pub const TTL: i64 = 7 * 24 * 3600;

pub fn now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("system clock")
        .as_secs() as i64
}
pub fn expired(issued: i64) -> bool {
    issued < now() - TTL
}
pub fn hash(b: &[u8]) -> String {
    hex::encode(Sha256::digest(b))
}
pub fn key(s: &str) -> Result<[u8; 32]> {
    hex::decode(s)?
        .try_into()
        .map_err(|_| anyhow::anyhow!("invalid key length"))
}
pub fn new_secret() -> String {
    hex::encode(SecretKey::generate(&mut OsRng).to_bytes())
}
pub struct Identity {
    private: SecretKey,
    pub public: String,
    last_peer: RefCell<Option<(String, SalsaBox)>>,
}

impl Identity {
    pub fn load(secret: &str) -> Result<Self> {
        let private = SecretKey::from(key(secret)?);
        Ok(Self {
            public: hex::encode(private.public_key().as_bytes()),
            private,
            last_peer: RefCell::new(None),
        })
    }

    // Keep one derived key per connection, even for profiles with many peers.
    // Permission to use a route is still checked against SQLite.
    fn cipher(&self, other: &str) -> Result<RefMut<'_, SalsaBox>> {
        let mut last = self.last_peer.borrow_mut();
        if last.as_ref().is_none_or(|(peer, _)| peer != other) {
            let peer = key(other)?;
            let dh = x25519_dalek::x25519(self.private.to_bytes(), peer);
            ensure!(dh != [0u8; 32], "invalid low-order peer key");
            let cipher = SalsaBox::new(&PublicKey::from(peer), &self.private);
            *last = Some((other.to_owned(), cipher));
        }
        Ok(RefMut::map(last, |entry| {
            &mut entry.as_mut().expect("peer key initialized").1
        }))
    }

    pub fn validate_peer(&self, other: &str) -> Result<()> {
        self.cipher(other)?;
        Ok(())
    }
}
#[derive(Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Artifact {
    pub name: String,
    pub sha256: String,
    pub hex: String,
}
impl Artifact {
    pub fn validate(&self) -> Result<()> {
        ensure!(
            !self.name.is_empty()
                && self.name.len() <= 200
                && !self.name.contains(['/', '\\'])
                && self.name != "."
                && self.name != "..",
            "invalid artifact label"
        );
        ensure!(self.hex.len() <= MAX_FILE * 2, "artifact too large");
        ensure!(
            hash(&hex::decode(&self.hex)?) == self.sha256,
            "artifact digest mismatch"
        );
        Ok(())
    }
}
#[derive(Clone, Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum Stage {
    Stored,
    WakeReserved,
    Opened,
    NeedsAttention,
    Parked,
    ReplyCommitted,
}

#[derive(Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Continuation {
    pub task: String,
    pub previous: String,
}

#[derive(Clone, Copy, Serialize, Deserialize, PartialEq, clap::ValueEnum)]
#[serde(rename_all = "snake_case")]
pub enum TurnState {
    InputRequired,
    Failed,
    Canceled,
}
impl TurnState {
    pub fn name(self) -> &'static str {
        match self {
            Self::InputRequired => "input_required",
            Self::Canceled => "canceled",
            Self::Failed => "failed",
        }
    }
}

#[derive(Clone, Serialize, Deserialize, PartialEq)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Body {
    Ask {
        goal: String,
        revision: Option<String>,
        artifact: Option<Artifact>,
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        request_check: bool,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        continuation: Option<Continuation>,
    },
    Reply {
        request: String,
        answer: String,
        evidence: Option<serde_json::Value>,
    },
    TurnStatus {
        request: String,
        state: TurnState,
        text: String,
    },
    Observe {
        request: String,
    },
    Observation {
        request: String,
        query: String,
        stage: Stage,
    },
    Collect {
        request: String,
    },
    Receipt {
        message: String,
        digest: String,
    },
}
impl Body {
    pub fn response_to(&self) -> Option<&str> {
        match self {
            Body::Reply { request, .. } | Body::TurnStatus { request, .. } => Some(request),
            _ => None,
        }
    }
}
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Message {
    pub id: String,
    pub issued: i64,
    pub body: Body,
}
impl Message {
    pub fn validate(&self) -> Result<()> {
        Uuid::parse_str(&self.id)?;
        ensure!(
            self.issued <= now() + 120 && self.issued >= now() - TTL,
            "expired or future message"
        );
        match &self.body {
            Body::Ask {
                goal,
                revision,
                artifact,
                request_check,
                continuation,
            } => {
                if let Some(link) = continuation {
                    Uuid::parse_str(&link.task)?;
                    Uuid::parse_str(&link.previous)?;
                    ensure!(
                        link.task != self.id
                            && link.previous != self.id
                            && !request_check
                            && revision.is_none()
                            && artifact.is_none(),
                        "invalid text continuation"
                    );
                }
                ensure!(
                    !request_check || (artifact.is_some() && revision.is_some()),
                    "fixture checks require a revision and artifact"
                );
                ensure!(
                    !goal.trim().is_empty() && goal.len() <= 16384,
                    "invalid goal"
                );
                if let Some(r) = revision {
                    ensure!(
                        [40, 64].contains(&r.len()) && r.bytes().all(|b| b.is_ascii_hexdigit()),
                        "use a full Git object ID"
                    );
                }
                if let Some(a) = artifact {
                    a.validate()?;
                }
            }
            Body::Reply {
                request,
                answer,
                evidence,
            } => {
                Uuid::parse_str(request)?;
                ensure!(
                    !answer.trim().is_empty() && answer.len() <= 16384,
                    "invalid answer"
                );
                ensure!(
                    serde_json::to_vec(evidence)?.len() < 4096,
                    "oversized evidence"
                );
            }
            Body::TurnStatus { request, text, .. } => {
                Uuid::parse_str(request)?;
                ensure!(
                    !text.trim().is_empty() && text.len() <= 16384,
                    "invalid task status text"
                );
            }
            Body::Observation { request, query, .. } => {
                Uuid::parse_str(request)?;
                Uuid::parse_str(query)?;
            }
            Body::Observe { request } | Body::Collect { request } => {
                Uuid::parse_str(request)?;
            }
            Body::Receipt { message, digest } => {
                Uuid::parse_str(message)?;
                ensure!(digest.len() == 64, "invalid receipt");
            }
        }
        Ok(())
    }
}
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Packet {
    pub version: u8,
    pub from: String,
    pub to: String,
    pub nonce: String,
    pub sealed: String,
}
pub fn seal(identity: &Identity, to: &str, m: &Message) -> Result<Packet> {
    let from = &identity.public;
    let nonce = SalsaBox::generate_nonce(&mut OsRng);
    let plaintext = serde_json::to_vec(&(1u8, from, to, m))?;
    let sealed = identity
        .cipher(to)?
        .encrypt(&nonce, plaintext.as_ref())
        .context("encrypt")?;
    Ok(Packet {
        version: 1,
        from: from.clone(),
        to: to.into(),
        nonce: hex::encode(nonce),
        sealed: hex::encode(sealed),
    })
}
pub fn open(identity: &Identity, p: &Packet) -> Result<Message> {
    ensure!(
        p.version == 1 && p.to == identity.public,
        "wrong recipient or version"
    );
    let nonce: [u8; 24] = hex::decode(&p.nonce)?
        .try_into()
        .map_err(|_| anyhow::anyhow!("invalid nonce"))?;
    let bytes = identity
        .cipher(&p.from)?
        .decrypt((&nonce).into(), hex::decode(&p.sealed)?.as_ref())
        .context("invalid authentication")?;
    let (v, from, to, m): (u8, String, String, Message) = serde_json::from_slice(&bytes)?;
    if v != 1 || from != p.from || to != p.to {
        bail!("identity mismatch")
    }
    m.validate()?;
    Ok(m)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn repeated_and_alternating_peers_open_only_their_own_fresh_packets() -> Result<()> {
        let sender = Identity::load(&new_secret())?;
        let first = Identity::load(&new_secret())?;
        let second = Identity::load(&new_secret())?;
        let msg = Message {
            id: Uuid::new_v4().to_string(),
            issued: now(),
            body: Body::Collect {
                request: Uuid::new_v4().to_string(),
            },
        };
        let mut nonces = std::collections::HashSet::new();
        for (intended, other) in [
            (&first, &second),
            (&first, &second),
            (&second, &first),
            (&first, &second),
        ] {
            let packet = seal(&sender, &intended.public, &msg)?;
            assert!(nonces.insert(packet.nonce.clone()));
            assert_eq!(open(intended, &packet)?.id, msg.id);
            assert!(open(other, &packet).is_err());
            assert!(sender.validate_peer(&"00".repeat(32)).is_err());
        }
        Ok(())
    }
}
