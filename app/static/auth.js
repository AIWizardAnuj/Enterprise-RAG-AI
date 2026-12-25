const COGNITO = {
  domain: "https://ap-southeast-22urtygdmh.auth.ap-southeast-2.amazoncognito.com",
  clientId: "20ci9k9f5pkc66ko8tnnshede",
  redirectUri: window.location.origin,
  scopes: "openid email profile",
};

function signIn() {
  const url = `${COGNITO.domain}/login?client_id=${COGNITO.clientId}`
    + `&response_type=code&scope=${encodeURIComponent(COGNITO.scopes)}`
    + `&redirect_uri=${encodeURIComponent(COGNITO.redirectUri)}`;
  window.location.href = url;
}

function signInWithGoogle() {
  const url = `${COGNITO.domain}/oauth2/authorize?identity_provider=Google`
    + `&client_id=${COGNITO.clientId}`
    + `&response_type=code&scope=${encodeURIComponent(COGNITO.scopes)}`
    + `&redirect_uri=${encodeURIComponent(COGNITO.redirectUri)}`;
  window.location.href = url;
}

function signOut() {
  sessionStorage.removeItem("id_token");
  sessionStorage.removeItem("access_token");
  const url = `${COGNITO.domain}/logout?client_id=${COGNITO.clientId}`
    + `&logout_uri=${encodeURIComponent(COGNITO.redirectUri)}`;
  window.location.href = url;
}

function getIdToken() {
  return sessionStorage.getItem("id_token");
}

function parseJwt(token) {
  try {
    const base64Url = token.split(".")[1];
    const base64 = base64Url.replace(/-/g, "+").replace(/_/g, "/");
    const jsonPayload = decodeURIComponent(
      atob(base64)
        .split("")
        .map(c => "%" + ("00" + c.charCodeAt(0).toString(16)).slice(-2))
        .join("")
    );
    return JSON.parse(jsonPayload);
  } catch {
    return null;
  }
}

function updateAuthUI() {
  const loggedOutEl = document.getElementById("authLoggedOut");
  const loggedInEl = document.getElementById("authLoggedIn");
  if (!loggedOutEl || !loggedInEl) return;

  const token = getIdToken();
  const claims = token ? parseJwt(token) : null;
  const isValid = claims && claims.exp && claims.exp * 1000 > Date.now();

  if (isValid) {
    const email = claims.email || "";
    const name = claims.name || email.split("@")[0] || "User";
    const avatarEl = document.getElementById("userAvatar");

    document.getElementById("userName").textContent = name;
    document.getElementById("userEmail").textContent = email;

    if (claims.picture) {
      const img = document.createElement("img");
      img.src = claims.picture;
      img.alt = name;
      img.referrerPolicy = "no-referrer";
      img.onerror = () => {
        avatarEl.textContent = name.charAt(0).toUpperCase();
      };
      avatarEl.replaceChildren(img);
    } else {
      avatarEl.textContent = name.charAt(0).toUpperCase();
    }

    loggedOutEl.style.display = "none";
    loggedInEl.style.display = "flex";
  } else {
    loggedOutEl.style.display = "flex";
    loggedInEl.style.display = "none";
  }
}

async function handleCognitoCallback() {
  const params = new URLSearchParams(window.location.search);
  const code = params.get("code");

  if (code) {
    const body = new URLSearchParams({
      grant_type: "authorization_code",
      client_id: COGNITO.clientId,
      code,
      redirect_uri: COGNITO.redirectUri,
    });

    const res = await fetch(`${COGNITO.domain}/oauth2/token`, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body,
    });

    if (res.ok) {
      const tokens = await res.json();
      sessionStorage.setItem("id_token", tokens.id_token);
      sessionStorage.setItem("access_token", tokens.access_token);
    }

    window.history.replaceState({}, document.title, window.location.pathname);
  }

  updateAuthUI();
}

async function authFetch(url, options = {}) {
  const token = getIdToken();
  const headers = new Headers(options.headers || {});
  if (token) headers.set("Authorization", `Bearer ${token}`);
  return fetch(url, { ...options, headers });
}

window.addEventListener("DOMContentLoaded", handleCognitoCallback);