"use strict";

async function encodeDeliveryImage(file, signature = false) {
  if (!file) return null;
  if (file.size > 24 * 1024 * 1024) throw new Error("Choose an image under 24 MB.");
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    await new Promise((resolve, reject) => {
      image.onload = resolve;
      image.onerror = () => reject(new Error("This device could not read the image. Try a JPEG or PNG."));
      image.src = url;
    });
    const scale = signature ? Math.min(1, 1000 / image.width, 450 / image.height) :
      Math.min(1, 1600 / Math.max(image.width, image.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(image.width * scale));
    canvas.height = Math.max(1, Math.round(image.height * scale));
    const context = canvas.getContext("2d");
    context.fillStyle = "#fff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL(signature ? "image/png" : "image/jpeg", .82).split(",")[1];
  } finally { URL.revokeObjectURL(url); }
}

function deliveryRequestKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
}
