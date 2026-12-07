// Account menu at the end of the tabs: who is logged in, change password, log out, and for
// admins a user list to add users, reset their passwords, change admin rights or delete them.
let me = null;
const acctMenu = $('acctmenu');

// The JSON reply of a POST, or an Error with the server's reason.
async function postJSON(url, body) {
  const r = await fetch(url, { method: 'POST', body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
function say(id, text, ok = false) { $(id).textContent = text; $(id).classList.toggle('ok', ok); }

fetch('me.json').then(r => r.json()).then(m => {
  me = m;
  $('acctbtn').textContent = m.name + ' ▾';
  $('acctwho').textContent = `Logged in as ${m.name}${m.admin ? ' (admin)' : ''}`;
  $('acctusers').hidden = !m.admin;
});

$('acctbtn').onclick = e => {
  e.stopPropagation();
  const r = $('acctbtn').getBoundingClientRect();  // fixed, since the tab bar scrolls sideways on phones
  acctMenu.style.top = r.bottom + 4 + 'px';
  acctMenu.style.right = Math.max(8, innerWidth - r.right) + 'px';
  acctMenu.hidden = !acctMenu.hidden;
};
document.addEventListener('click', e => { if (!acctMenu.contains(e.target)) acctMenu.hidden = true; });
acctMenu.onclick = () => { acctMenu.hidden = true; };

$('acctlogout').onclick = async () => { await fetch('logout', { method: 'POST' }); location.href = './'; };

$('acctpw').onclick = () => { $('pwform').reset(); say('pwmsg', ''); $('pwdlg').showModal(); };
$('pwcancel').onclick = () => $('pwdlg').close();
$('pwform').onsubmit = async e => {
  e.preventDefault();
  if ($('pwnew').value !== $('pwnew2').value) return say('pwmsg', "The new passwords don't match.");
  try {
    await postJSON('password', { old: $('pwold').value, new: $('pwnew').value });
    $('pwform').reset();
    say('pwmsg', 'Password changed. Your other devices are logged out.', true);
  } catch (err) { say('pwmsg', err.message); }
};

function renderUsers(users) {
  const t = $('userlist');
  t.replaceChildren();
  for (const u of users) {
    const tr = t.insertRow();
    const who = tr.insertCell();
    who.append(el('b', '', u.name));
    if (u.admin) who.append(el('span', 'badge', 'admin'));
    if (u.name === me?.name) who.append(el('span', 'dim', ' (you)'));
    tr.insertCell().append(el('span', 'dim', `${u.decks} deck${u.decks === 1 ? '' : 's'}${u.collection ? ', collection' : ''}`));
    const acts = tr.insertCell();
    const act = (label, fn) => { const b = el('button', '', label); b.type = 'button'; b.onclick = fn; acts.append(b, ' '); };
    act('Set password', async () => {
      const pw = prompt(`New password for ${u.name} (8+ characters). They'll be logged out everywhere.`);
      if (pw) await manage({ action: 'password', name: u.name, password: pw }, `Password for ${u.name} changed.`);
    });
    if (u.name === me?.name) continue;
    act(u.admin ? 'Remove admin' : 'Make admin', () => manage({ action: 'admin', name: u.name, admin: !u.admin }));
    act('Delete', async () => {
      if (confirm(`Delete ${u.name}? Their decks and collection go with it.`)) await manage({ action: 'delete', name: u.name }, `${u.name} deleted.`);
    });
  }
}
async function manage(req, done = '') {
  try { renderUsers(await postJSON('users.json', req)); say('umsg', done, true); return true; }
  catch (err) { say('umsg', err.message); return false; }
}

$('acctusers').onclick = async () => {
  $('userform').reset(); say('umsg', '');
  renderUsers(await (await fetch('users.json')).json());
  $('usersdlg').showModal();
};
$('uclose').onclick = () => $('usersdlg').close();
$('userform').onsubmit = async e => {
  e.preventDefault();
  const name = $('unew').value.trim().toLowerCase();
  if (await manage({ action: 'add', name, password: $('upw').value, admin: $('uadmin').checked }, `Added ${name}.`)) $('userform').reset();
};
