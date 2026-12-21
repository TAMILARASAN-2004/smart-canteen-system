document.addEventListener("DOMContentLoaded", function () {
    document.body.classList.add("page-ready");

    document.querySelectorAll("a[href]").forEach(function (link) {
        link.addEventListener("click", function (event) {
            const target = new URL(link.href, window.location.href);
            if (target.origin !== window.location.origin || link.target === "_blank" || event.metaKey || event.ctrlKey || event.shiftKey) {
                return;
            }
            event.preventDefault();
            document.body.classList.add("page-leaving");
            window.setTimeout(function () {
                window.location.href = link.href;
            }, 220);
        });
    });

    const revealTargets = document.querySelectorAll(
        ".food-card, .card, .order-card, table, .form-container, .contact, .success-box, .feature-card, .meal-card, .step-card, .cta-banner, .dashboard, .page, .welcome, .popular-section, .highlights, .process"
    );

    revealTargets.forEach(function (element, index) {
        element.style.setProperty("--reveal-delay", (index * 70) + "ms");
        if (!element.classList.contains("reveal-item")) {
            element.classList.add("reveal-item");
        }
    });

    const backButton = document.createElement("button");
    backButton.type = "button";
    backButton.className = "back-button";
    backButton.setAttribute("aria-label", "Go back to the previous page");
    backButton.innerHTML = "<span aria-hidden=\"true\">&larr;</span> Back";
    backButton.addEventListener("click", function () {
        if (window.history.length > 1) {
            window.history.back();
        } else {
            window.location.href = "/";
        }
    });
    document.body.appendChild(backButton);

    const forms = document.querySelectorAll("form");
    forms.forEach(function (form) {
        form.addEventListener("submit", function () {
            const button = form.querySelector("button[type='submit']");
            if (button && !button.classList.contains("cancel-button")) {
                button.disabled = true;
                button.style.opacity = "0.7";
            }
        });
    });

    function updateOrderCountdowns() {
        document.querySelectorAll(".order-countdown[data-cutoff]").forEach(function (element) {
            const cutoff = new Date(element.dataset.cutoff).getTime();
            const remaining = cutoff - Date.now();

            if (remaining <= 0) {
                element.textContent = "Ordering closed";
                return;
            }

            const totalSeconds = Math.floor(remaining / 1000);
            const hours = Math.floor(totalSeconds / 3600);
            const minutes = Math.floor((totalSeconds % 3600) / 60);
            const seconds = totalSeconds % 60;
            element.textContent = "Order countdown: " + hours + "h "
                + String(minutes).padStart(2, "0") + "m "
                + String(seconds).padStart(2, "0") + "s";
        });
    }

    updateOrderCountdowns();
    window.setInterval(updateOrderCountdowns, 1000);
});
