(function () {
  const saved = localStorage.getItem("trace-theme");
  if (saved) document.documentElement.dataset.theme = saved;

  document.getElementById("themeToggle")?.addEventListener("click", function () {
    const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("trace-theme", next);
  });
  document.querySelectorAll("[data-set-theme]").forEach(function (button) {
    button.addEventListener("click", function () {
      const theme = button.dataset.setTheme;
      document.documentElement.dataset.theme = theme;
      localStorage.setItem("trace-theme", theme);
    });
  });

  document.getElementById("collapseSidebar")?.addEventListener("click", function () {
    document.body.classList.toggle("sidebar-collapsed");
  });

  const passwordInput = document.querySelector("[data-password-input]");
  const passwordReveal = document.querySelector("[data-password-reveal]");
  if (passwordInput && passwordReveal) {
    const showPassword = function () {
      passwordInput.type = "text";
      passwordReveal.setAttribute("aria-pressed", "true");
      passwordReveal.setAttribute("aria-label", "Release to hide password");
    };
    const hidePassword = function () {
      passwordInput.type = "password";
      passwordReveal.setAttribute("aria-pressed", "false");
      passwordReveal.setAttribute("aria-label", "Hold to show password");
    };

    passwordReveal.addEventListener("pointerdown", showPassword);
    passwordReveal.addEventListener("pointerleave", hidePassword);
    passwordReveal.addEventListener("pointercancel", hidePassword);
    window.addEventListener("pointerup", hidePassword);
    passwordReveal.addEventListener("keydown", function (event) {
      if (event.key === " " || event.key === "Enter") {
        event.preventDefault();
        showPassword();
      }
    });
    passwordReveal.addEventListener("keyup", function (event) {
      if (event.key === " " || event.key === "Enter") hidePassword();
    });
    passwordReveal.addEventListener("blur", hidePassword);
  }

  const loginPage = document.querySelector(".login-page");
  if (loginPage) {
    const cues = Array.from(loginPage.querySelectorAll(".login-cue"));
    loginPage.addEventListener("pointermove", function (event) {
      if (event.pointerType === "touch") return;
      const bounds = loginPage.getBoundingClientRect();
      const pointerX = event.clientX - bounds.left;
      const pointerY = event.clientY - bounds.top;
      loginPage.style.setProperty("--pointer-x", pointerX + "px");
      loginPage.style.setProperty("--pointer-y", pointerY + "px");

      cues.forEach(function (cue) {
        const cueBounds = cue.getBoundingClientRect();
        const distance = Math.hypot(
          event.clientX - (cueBounds.left + cueBounds.width / 2),
          event.clientY - (cueBounds.top + cueBounds.height / 2)
        );
        cue.classList.toggle("is-visible", distance <= 112);
      });
    });
    loginPage.addEventListener("pointerleave", function () {
      loginPage.style.setProperty("--pointer-x", "-200px");
      loginPage.style.setProperty("--pointer-y", "-200px");
      cues.forEach(function (cue) { cue.classList.remove("is-visible"); });
    });
  }

  const searchPanel = document.querySelector("[data-smart-search]");
  if (searchPanel) {
    const searchButton = searchPanel.querySelector("[data-smart-search-button]");
    const searchStatus = searchPanel.querySelector("[data-search-status]");
    const searchLoading = searchPanel.querySelector("[data-search-loading]");
    const queryContainer = searchPanel.querySelector("[data-search-query-container]");
    const queryText = searchPanel.querySelector("[data-search-query]");
    const sourceContainer = searchPanel.querySelector("[data-search-sources]");
    const resultsContainer = searchPanel.querySelector("[data-search-results]");

    searchButton.addEventListener("click", async function () {
      searchButton.disabled = true;
      searchButton.textContent = "Searching…";
      searchLoading.hidden = false;
      searchStatus.textContent = "Preparing a sanitized query and searching public sources…";
      sourceContainer.replaceChildren();
      resultsContainer.replaceChildren();

      try {
        const response = await fetch(searchPanel.dataset.searchUrl, {
          method: "POST",
          headers: {
            "Accept": "application/json",
            "X-Requested-With": "XMLHttpRequest"
          },
          credentials: "same-origin"
        });
        const data = await response.json();
        if (!response.ok) throw new Error("Search request failed.");

        queryText.textContent = data.query || "No safe search terms were identified.";
        queryContainer.hidden = false;

        (Array.isArray(data.sources) ? data.sources : [])
          .filter(function (source) { return source.status === "unavailable" || source.status === "skipped"; })
          .forEach(function (source) {
            const note = document.createElement("p");
            note.className = "smart-search-source-note " + source.status;
            note.textContent = source.name + ": " + source.message;
            sourceContainer.appendChild(note);
          });

        const results = Array.isArray(data.results) ? data.results : [];
        results.forEach(function (result) {
          let linkUrl;
          try {
            linkUrl = new URL(result.url);
          } catch (error) {
            return;
          }
          if (linkUrl.protocol !== "https:") return;

          const card = document.createElement("article");
          card.className = "smart-search-result";
          const metadata = document.createElement("div");
          metadata.className = "smart-search-result-meta";
          const source = document.createElement("span");
          source.className = "smart-search-source-label";
          source.textContent = result.source || "Technical resource";
          metadata.appendChild(source);
          if (result.meta) {
            const detail = document.createElement("span");
            detail.textContent = result.meta;
            metadata.appendChild(detail);
          }

          const title = document.createElement("a");
          title.className = "smart-search-result-title";
          title.href = linkUrl.href;
          title.target = "_blank";
          title.rel = "noopener noreferrer";
          title.textContent = result.title || "Open technical resource";
          const excerpt = document.createElement("p");
          excerpt.textContent = result.excerpt || "No preview is available.";

          card.append(metadata, title, excerpt);
          if (Array.isArray(result.tags) && result.tags.length) {
            const tags = document.createElement("div");
            tags.className = "smart-search-tags";
            result.tags.forEach(function (tag) {
              const label = document.createElement("span");
              label.textContent = tag;
              tags.appendChild(label);
            });
            card.appendChild(tags);
          }
          resultsContainer.appendChild(card);
        });

        if (!resultsContainer.childElementCount) {
          searchStatus.textContent = data.query
            ? "No relevant results found. Check the source notes above and try refreshing later."
            : "No safe error terms were found. Add an exception, error message, or technology to the report.";
        } else {
          const count = resultsContainer.childElementCount;
          searchStatus.textContent = "Found " + count + (count === 1 ? " relevant result." : " relevant results.");
        }
        searchButton.textContent = "Refresh search";
      } catch (error) {
        searchStatus.textContent = "Smart Error Search could not complete. Please try again.";
        searchButton.textContent = "Try again";
      } finally {
        searchLoading.hidden = true;
        searchButton.disabled = false;
      }
    });
  }

  document.querySelectorAll("[data-edit-user]").forEach(function (button) {
    button.addEventListener("click", function () {
      document.getElementById("editUserForm").action = "/team/" + button.dataset.editUser + "/edit";
      document.getElementById("editName").value = button.dataset.name;
      document.getElementById("editRole").value = button.dataset.role;
      document.getElementById("editActive").value = button.dataset.active;
      openModal("editUserModal");
    });
  });

  window.openModal = function (id) {
    const modal = document.getElementById(id);
    if (modal) { modal.classList.add("open"); modal.setAttribute("aria-hidden", "false"); }
  };
  window.closeModal = function (id) {
    const modal = document.getElementById(id);
    if (modal) { modal.classList.remove("open"); modal.setAttribute("aria-hidden", "true"); }
  };
  document.querySelectorAll(".modal").forEach(function (modal) {
    modal.addEventListener("click", function (event) { if (event.target === modal) closeModal(modal.id); });
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") document.querySelectorAll(".modal.open").forEach(function (modal) { closeModal(modal.id); });
    if (event.key === "/" && !["INPUT","TEXTAREA","SELECT"].includes(document.activeElement.tagName)) {
      const search = document.getElementById("searchInput");
      if (search) { event.preventDefault(); search.focus(); }
    }
    if (event.key.toLower && event.key.toLower() === "c" && !event.ctrlKey && !event.metaKey && !event.altKey &&
        !["INPUT","TEXTAREA","SELECT"].includes(document.activeElement.tagName)) {
      const createLink = document.querySelector(".header-actions .button.primary");
      if (createLink) window.location.href = createLink.href;
    }
  });
})();
