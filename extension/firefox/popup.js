const status = document.getElementById("status");
fetch("http://127.0.0.1:56900/", { cache: "no-store" })
  .then((response) => { status.textContent = response.ok ? "Tuxedo Download Manager is connected" : "Tuxedo Download Manager is not responding"; })
  .catch(() => { status.textContent = "Start Tuxedo Download Manager to connect"; });
