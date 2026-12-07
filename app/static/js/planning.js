const generationForm = document.querySelector("[data-planning-generate]");

if (generationForm) {
    const submit = generationForm.querySelector("button[type='submit']");
    const message = generationForm.querySelector("[data-planning-processing]");

    generationForm.addEventListener("submit", (event) => {
        if (submit.disabled) {
            event.preventDefault();
            return;
        }
        submit.disabled = true;
        message.hidden = false;
        generationForm.setAttribute("aria-busy", "true");
    });

    window.addEventListener("pageshow", () => {
        submit.disabled = false;
        message.hidden = true;
        generationForm.removeAttribute("aria-busy");
    });
}
