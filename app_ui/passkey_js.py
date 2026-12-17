"""Browser side of the passkey ceremonies: `window.__pbPasskey`.

No library — `navigator.credentials` and base64url conversion. Options are
fetched ahead of the click (`prepare`), because Safari only lets a page call
WebAuthn within the click's user activation, and a round trip to the server
first can use it up. A prepared challenge is kept 90 s (the server's lasts 120).

Results go back to the page as plain objects: {ok, error, needs_token, name}.
"""

PASSKEY_JS = r"""
<script>
(function(){
  if (window.__pbPasskey) return;
  function b64uToBuf(s){ s=s.replace(/-/g,'+').replace(/_/g,'/'); while(s.length%4) s+='=';
    var b=atob(s), u=new Uint8Array(b.length); for(var i=0;i<b.length;i++) u[i]=b.charCodeAt(i); return u.buffer; }
  function bufToB64u(buf){ var u=new Uint8Array(buf), s=''; for(var i=0;i<u.length;i++) s+=String.fromCharCode(u[i]);
    return btoa(s).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,''); }
  function creationOptions(o){
    if (window.PublicKeyCredential && PublicKeyCredential.parseCreationOptionsFromJSON)
      return PublicKeyCredential.parseCreationOptionsFromJSON(o);
    o.challenge=b64uToBuf(o.challenge); o.user.id=b64uToBuf(o.user.id);
    (o.excludeCredentials||[]).forEach(function(c){ c.id=b64uToBuf(c.id); });
    return o; }
  function requestOptions(o){
    if (window.PublicKeyCredential && PublicKeyCredential.parseRequestOptionsFromJSON)
      return PublicKeyCredential.parseRequestOptionsFromJSON(o);
    o.challenge=b64uToBuf(o.challenge);
    (o.allowCredentials||[]).forEach(function(c){ c.id=b64uToBuf(c.id); });
    return o; }
  function credJSON(c){
    try { if (c.toJSON) return c.toJSON(); } catch(e) {}
    var r=c.response, out={id:c.id, rawId:bufToB64u(c.rawId), type:c.type,
      clientExtensionResults:(c.getClientExtensionResults?c.getClientExtensionResults():{}),
      authenticatorAttachment:c.authenticatorAttachment||null, response:{clientDataJSON:bufToB64u(r.clientDataJSON)}};
    if (r.attestationObject){ out.response.attestationObject=bufToB64u(r.attestationObject);
      out.response.transports=(r.getTransports?r.getTransports():[]); }
    if (r.authenticatorData){ out.response.authenticatorData=bufToB64u(r.authenticatorData);
      out.response.signature=bufToB64u(r.signature);
      out.response.userHandle=r.userHandle?bufToB64u(r.userHandle):null; }
    return out; }
  function post(url, body){
    return fetch(url,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(body||{})}).then(function(r){ return r.json().catch(function(){ return {ok:false,error:'server'}; }); }); }
  var cache={};
  function prepare(kind){
    var url = kind==='register' ? '/api/auth/passkey/register/options' : '/api/auth/passkey/login/options';
    var p = post(url,{}).then(function(o){ if(o && o.error) throw new Error(o.error); return o; });
    cache[kind]={t:Date.now(), p:p};
    p.catch(function(){});
    return p; }
  function options(kind){
    var c=cache[kind]; delete cache[kind];
    if (c && Date.now()-c.t < 90000) return c.p;
    return prepare(kind); }
  function fail(e){
    var n=(e && e.name)||'';
    if (n==='NotAllowedError' || n==='AbortError') return {ok:false,error:'cancelled'};
    if (n==='InvalidStateError') return {ok:false,error:'exists'};
    if (n==='SecurityError') return {ok:false,error:'insecure'};
    return {ok:false,error:(e && e.message) || 'failed'}; }
  window.__pbPasskey = {
    // A secure context (HTTPS or localhost) and a host name: WebAuthn refuses
    // an IP address as the passkey's domain, even 127.0.0.1.
    supported: function(){ var h=location.hostname;
      return !!(window.isSecureContext && window.PublicKeyCredential && navigator.credentials)
        && !/^[0-9.]+$/.test(h) && h.indexOf(':')<0 && h.charAt(0)!=='['; },
    prepare: prepare,
    signIn: function(){
      if (!this.supported()) return Promise.resolve({ok:false,error:'unsupported'});
      return options('login').then(function(o){
        return navigator.credentials.get({publicKey:requestOptions(o)});
      }).then(function(c){
        return post('/api/auth/passkey/login/verify',{credential:credJSON(c)});
      }).catch(fail).finally(function(){ prepare('login'); }); },
    register: function(name){
      if (!this.supported()) return Promise.resolve({ok:false,error:'unsupported'});
      return options('register').then(function(o){
        return navigator.credentials.create({publicKey:creationOptions(o)});
      }).then(function(c){
        return post('/api/auth/passkey/register/verify',{credential:credJSON(c), name:name||''});
      }).catch(fail); }
  };
})();
</script>
"""
