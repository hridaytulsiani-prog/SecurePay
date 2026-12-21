/* SecurePay "Pay with EscroSafe" button SDK (drop-in, no dependencies).
 *
 * What it does: turns a plain button on the merchant's own website into a
 * one-click redirect to the buyer's Omniware payment page for THAT order --
 * amount, customer and order id prefilled by the server, so the buyer never
 * sees a manual-entry page.
 *
 * Merchant site usage:
 *   <script src="https://PAYMENTS_HOST/static/payments/securepay-button.js"
 *           data-api-base="https://PAYMENTS_HOST"
 *           data-merchant-key="MERCHANT_KEY"></script>
 *   <button data-securepay-pay
 *           data-order-id="ORD-1001" data-amount="10.02" data-currency="INR"
 *           data-name="Rohith" data-email="buyer@example.com" data-phone="9876543210"
 *           data-address="Mumbai" data-city="Mumbai" data-state="MH" data-country="IND" data-pincode="400001">
 *     Pay with EscroSafe
 *   </button>
 *
 * Flow on click: POST /payments/v1/checkout-sessions/ -> POST
 * .../<session_id>/payment/ -> window.location.href = payment_url (the live
 * Omniware page for this order, UPI first). Never link the static test link
 * -- it carries no order and always asks for values manually.
 */
(function () {
  "use strict";

  var scripts = document.getElementsByTagName("script");
  var loader = scripts[scripts.length - 1];
  var API_BASE = (loader.getAttribute("data-api-base") || "").replace(/\/+$/, "");
  var MERCHANT_KEY = loader.getAttribute("data-merchant-key") || "";

  function note(btn, message, isError) {
    var host = btn.parentElement;
    var el = host.querySelector("[data-securepay-note]");
    if (!el) {
      el = document.createElement("div");
      el.setAttribute("data-securepay-note", "1");
      el.style.cssText = "margin-top:8px;font-size:13px;";
      host.appendChild(el);
    }
    el.style.color = isError ? "#b42318" : "#555";
    el.textContent = message;
  }

  function postJSON(url, body) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then(function (resp) {
      return resp.json().then(function (data) {
        if (!resp.ok || data.ok === false) {
          throw new Error((data && (data.error || data.message)) || ("Request failed (" + resp.status + ")"));
        }
        return data;
      });
    });
  }

  function onPayClick(event) {
    var btn = event.currentTarget;
    if (btn.disabled) return;
    if (!API_BASE || !MERCHANT_KEY) {
      note(btn, "SecurePay button is not configured (api base / merchant key missing).", true);
      return;
    }
    var d = btn.dataset;
    if (!d.orderId || !d.amount) {
      note(btn, "Order id and amount are required on the Pay button.", true);
      return;
    }
    var original = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Starting secure payment…";
    note(btn, "", false);

    var customer = {
      name: d.name || "",
      email: d.email || "",
      phone: d.phone || "",
      address: d.address || "",
      city: d.city || "",
      state: d.state || "",
      country: d.country || "IND",
      pincode: d.pincode || d.zipCode || "",
    };
    var order = { order_id: d.orderId, amount: d.amount, currency: d.currency || "INR" };

    postJSON(API_BASE + "/payments/v1/checkout-sessions/", {
      merchant_key: MERCHANT_KEY,
      customer: customer,
      order: order,
      source_url: window.location.href,
    })
      .then(function (session) {
        if (!session.session_id) {
          throw new Error("No checkout session returned. Please try again.");
        }
        // Go straight to the live Omniware payment page for this order --
        // the localhost confirm page is skipped entirely.
        return postJSON(
          API_BASE + "/payments/v1/checkout-sessions/" + encodeURIComponent(session.session_id) + "/payment/",
          {}
        ).then(function (pay) {
          if (!pay.payment_url) {
            throw new Error("No payment page returned. Please try again.");
          }
          return pay.payment_url;
        }).catch(function () {
          if (!session.checkout_url) {
            throw new Error("No payment page returned. Please try again.");
          }
          return session.checkout_url;
        });
      })
      .then(function (url) {
        window.location.href = url;
      })
      .catch(function (err) {
        btn.disabled = false;
        btn.textContent = original;
        note(btn, err && err.message ? err.message : "Payment could not start.", true);
      });
  }

  function init() {
    var buttons = document.querySelectorAll("[data-securepay-pay]");
    for (var i = 0; i < buttons.length; i++) {
      buttons[i].addEventListener("click", onPayClick);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
