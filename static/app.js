(function () {
  "use strict";

  function query(selector, root) {
    return (root || document).querySelector(selector);
  }

  function queryAll(selector, root) {
    return Array.from((root || document).querySelectorAll(selector));
  }

  function setTemporaryLabel(button, text) {
    if (!button) return;
    var original = button.dataset.label || button.textContent;
    button.dataset.label = original;
    button.textContent = text;
    window.setTimeout(function () {
      button.textContent = original;
    }, 1200);
  }

  async function copyText(text, button) {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setTemporaryLabel(button, "Copied");
    } catch (_error) {
      window.prompt("Copy manually:", text);
    }
  }

  function setStatus(el, message, isError) {
    if (!el) return;
    el.textContent = message || "";
    el.classList.remove("status-error", "status-ok");
    if (message) {
      el.classList.add(isError ? "status-error" : "status-ok");
    }
  }

  function submitPost(url, fields) {
    if (!url) return;
    var form = document.createElement("form");
    form.method = "post";
    form.action = url;

    Object.keys(fields || {}).forEach(function (key) {
      var input = document.createElement("input");
      input.type = "hidden";
      input.name = key;
      input.value = fields[key];
      form.appendChild(input);
    });

    document.body.appendChild(form);
    form.submit();
  }

  var serverUrl = query("#server-url");
  var copyServerButton = query("#copy-server-url");
  if (copyServerButton && serverUrl) {
    copyServerButton.addEventListener("click", function () {
      copyText(serverUrl.textContent.trim(), copyServerButton);
    });
  }

  var uploadForm = query("#upload-form");
  var fileInput = query("#file-input");
  var dropzone = query("#dropzone");
  var fileCount = query("#file-count");
  var progressWrap = query("#upload-progress-wrap");
  var progressBar = query("#upload-progress-bar");
  var progressText = query("#upload-progress-text");
  var uploadStatus = query("#upload-status");
  var isUploading = false;

  function updateFileCount() {
    if (!fileInput || !fileCount) return;
    var total = fileInput.files ? fileInput.files.length : 0;
    if (total === 0) {
      fileCount.textContent = "No files selected";
      return;
    }
    fileCount.textContent = total === 1 ? "1 file selected" : total + " files selected";
  }

  if (fileInput) {
    fileInput.addEventListener("change", updateFileCount);
    updateFileCount();
  }

  if (dropzone) {
    ["dragenter", "dragover"].forEach(function (eventName) {
      dropzone.addEventListener(eventName, function (event) {
        event.preventDefault();
        dropzone.classList.add("dragging");
      });
    });

    ["dragleave", "drop"].forEach(function (eventName) {
      dropzone.addEventListener(eventName, function (event) {
        event.preventDefault();
        dropzone.classList.remove("dragging");
      });
    });

    dropzone.addEventListener("drop", function (event) {
      if (!fileInput || !event.dataTransfer || !event.dataTransfer.files) return;
      try {
        var dt = new DataTransfer();
        Array.from(event.dataTransfer.files).forEach(function (file) {
          dt.items.add(file);
        });
        fileInput.files = dt.files;
      } catch (_error) {
        fileInput.files = event.dataTransfer.files;
      }
      updateFileCount();
    });
  }

  function runUploadRequest(actionUrl, data) {
    if (!actionUrl || !data || isUploading) return;

    isUploading = true;
    var xhr = new XMLHttpRequest();
    xhr.open("POST", actionUrl, true);
    xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");

    if (progressWrap) progressWrap.hidden = false;
    if (progressBar) progressBar.style.width = "0%";
    if (progressText) progressText.textContent = "0%";
    setStatus(uploadStatus, "Uploading...", false);

    xhr.upload.addEventListener("progress", function (progressEvent) {
      if (!progressEvent.lengthComputable) return;
      var percent = Math.round((progressEvent.loaded / progressEvent.total) * 100);
      if (progressBar) progressBar.style.width = percent + "%";
      if (progressText) progressText.textContent = percent + "%";
    });

    xhr.addEventListener("load", function () {
      var payload = {};
      try {
        payload = JSON.parse(xhr.responseText || "{}");
      } catch (_error) {
        payload = {};
      }

      if (xhr.status >= 200 && xhr.status < 300) {
        setStatus(uploadStatus, payload.message || "Upload complete.", false);
        window.setTimeout(function () {
          var next = payload.redirect_url || window.location.href;
          window.location.assign(next);
        }, 300);
        return;
      }

      setStatus(uploadStatus, payload.message || "Upload failed. Check file size and retry.", true);
      isUploading = false;
    });

    xhr.addEventListener("error", function () {
      setStatus(uploadStatus, "Network error while uploading.", true);
      isUploading = false;
    });

    xhr.send(data);
  }

  function triggerContextUpload(uploadUrl, targetPath) {
    if (!uploadUrl) return;

    var picker = document.createElement("input");
    picker.type = "file";
    picker.multiple = true;
    picker.style.display = "none";
    document.body.appendChild(picker);

    picker.addEventListener(
      "change",
      function () {
        var files = picker.files ? Array.from(picker.files) : [];
        if (picker.parentNode) {
          picker.parentNode.removeChild(picker);
        }
        if (files.length === 0) return;

        var formData = new FormData();
        formData.set("current_path", targetPath || "");
        files.forEach(function (file) {
          formData.append("files", file);
        });
        runUploadRequest(uploadUrl, formData);
      },
      { once: true },
    );

    picker.click();
  }

  if (uploadForm && fileInput) {
    uploadForm.addEventListener("submit", function (event) {
      var total = fileInput.files ? fileInput.files.length : 0;
      if (total === 0) return;

      event.preventDefault();
      var data = new FormData(uploadForm);
      runUploadRequest(uploadForm.action, data);
    });
  }

  var bundleForm = query("#bundle-form");
  var bundleButton = query("#bundle-btn");
  var selectedCount = query("#selected-count");
  var clearSelection = query("#clear-selection");
  var selectAll = query("#select-all");
  var rowChecks = queryAll(".row-select");

  function refreshSelectionUi() {
    var selected = rowChecks.filter(function (checkbox) {
      return checkbox.checked;
    }).length;

    if (selectedCount) {
      selectedCount.textContent = selected + " selected";
    }
    if (bundleButton) {
      bundleButton.disabled = selected === 0;
    }
    if (selectAll) {
      selectAll.checked = selected > 0 && selected === rowChecks.length;
      selectAll.indeterminate = selected > 0 && selected < rowChecks.length;
    }

    queryAll(".finder-item").forEach(function (item) {
      var checkbox = query(".finder-select", item);
      if (!checkbox) return;
      item.classList.toggle("selected", checkbox.checked);
    });
  }

  if (selectAll) {
    selectAll.addEventListener("change", function () {
      rowChecks.forEach(function (checkbox) {
        checkbox.checked = selectAll.checked;
      });
      refreshSelectionUi();
    });
  }

  if (clearSelection) {
    clearSelection.addEventListener("click", function () {
      rowChecks.forEach(function (checkbox) {
        checkbox.checked = false;
      });
      refreshSelectionUi();
    });
  }

  rowChecks.forEach(function (checkbox) {
    checkbox.addEventListener("change", refreshSelectionUi);
  });

  if (bundleForm) {
    bundleForm.addEventListener("submit", function (event) {
      var selected = rowChecks.some(function (checkbox) {
        return checkbox.checked;
      });
      if (selected) return;
      event.preventDefault();
      if (uploadStatus) uploadStatus.textContent = "Select at least one item for zip download.";
    });
  }

  queryAll(".finder-item").forEach(function (card) {
    var cardSelect = query(".finder-select", card);
    if (cardSelect) {
      card.addEventListener("click", function (event) {
        if (event.target.closest("a,button,form,input,label")) return;
        cardSelect.checked = !cardSelect.checked;
        refreshSelectionUi();
      });
    }

    if (card.dataset.isDir === "1") {
      card.addEventListener("dblclick", function (event) {
        if (event.target.closest("button,form,input")) return;
        var target = card.dataset.openUrl || "";
        if (target) {
          window.location.assign(target);
        }
      });
    }
  });

  refreshSelectionUi();

  queryAll(".rename-btn").forEach(function (button) {
    button.addEventListener("click", function () {
      var current = button.dataset.name || "";
      var action = button.dataset.url || "";
      var returnPath = button.dataset.returnPath || "";
      if (!action) return;

      var next = window.prompt("New name:", current);
      if (!next || next.trim() === "" || next === current) return;

      var form = document.createElement("form");
      form.method = "post";
      form.action = action;

      var inputName = document.createElement("input");
      inputName.type = "hidden";
      inputName.name = "new_name";
      inputName.value = next.trim();
      form.appendChild(inputName);

      var inputPath = document.createElement("input");
      inputPath.type = "hidden";
      inputPath.name = "return_path";
      inputPath.value = returnPath;
      form.appendChild(inputPath);

      document.body.appendChild(form);
      form.submit();
    });
  });

  queryAll(".copy-link-btn").forEach(function (button) {
    button.addEventListener("click", function () {
      copyText(button.dataset.link || "", button);
    });
  });

  var contextMenu = query("#context-menu");
  var contextItemButtons = contextMenu ? queryAll(".context-item", contextMenu) : [];
  var contextColorBlock = contextMenu ? query('[data-role="folder-colors"]', contextMenu) : null;
  var contextColorButtons = contextMenu ? queryAll(".color-swatch", contextMenu) : [];
  var contextState = {
    item: null,
    currentPath: "",
    mkdirUrl: "",
    uploadUrl: "",
  };

  function hideContextMenu() {
    if (!contextMenu) return;
    contextMenu.hidden = true;
    contextMenu.style.left = "-9999px";
    contextMenu.style.top = "-9999px";
  }

  function setContextVisibility(command, visible) {
    var node = query('[data-cmd="' + command + '"]', contextMenu);
    if (!node) return;
    node.hidden = !visible;
  }

  function showContextMenu(event, state) {
    if (!contextMenu) return;
    contextState = state;

    var hasItem = !!state.item;
    var isDir = hasItem && state.item.isDir;
    var isFile = hasItem && !state.item.isDir;

    setContextVisibility("open", isDir);
    setContextVisibility("download", isFile);
    setContextVisibility("copy-link", isFile);
    setContextVisibility("upload", true);
    setContextVisibility("rename", hasItem);
    setContextVisibility("delete", hasItem);
    setContextVisibility("new-folder", true);

    if (contextColorBlock) {
      contextColorBlock.hidden = !isDir;
      if (isDir) {
        contextColorButtons.forEach(function (swatch) {
          swatch.classList.toggle("active", swatch.dataset.color === state.item.folderColor);
        });
      }
    }

    contextMenu.hidden = false;
    contextMenu.style.left = "-9999px";
    contextMenu.style.top = "-9999px";

    var width = contextMenu.offsetWidth;
    var height = contextMenu.offsetHeight;
    var left = event.clientX;
    var top = event.clientY;

    if (left + width + 10 > window.innerWidth) {
      left = Math.max(8, window.innerWidth - width - 10);
    }
    if (top + height + 10 > window.innerHeight) {
      top = Math.max(8, window.innerHeight - height - 10);
    }

    contextMenu.style.left = left + "px";
    contextMenu.style.top = top + "px";
  }

  function contextItemFromElement(element) {
    if (!element) return null;
    return {
      path: element.dataset.relPath || "",
      name: element.dataset.name || "",
      isDir: element.dataset.isDir === "1",
      openUrl: element.dataset.openUrl || "",
      downloadUrl: element.dataset.downloadUrl || "",
      directLink: element.dataset.directLink || "",
      renameUrl: element.dataset.renameUrl || "",
      deleteUrl: element.dataset.deleteUrl || "",
      colorUrl: element.dataset.colorUrl || "",
      folderColor: element.dataset.folderColor || "blue",
      returnPath: element.dataset.returnPath || "",
      element: element,
    };
  }

  contextItemButtons.forEach(function (button) {
    button.addEventListener("click", function () {
      var cmd = button.dataset.cmd || "";
      var item = contextState.item;
      var currentPath = contextState.currentPath || "";

      if (cmd === "new-folder") {
        var folderName = window.prompt("New folder name:");
        if (!folderName || folderName.trim() === "") return;
        submitPost(contextState.mkdirUrl, {
          current_path: currentPath,
          folder_name: folderName.trim(),
        });
        return;
      }

      if (cmd === "upload") {
        var uploadTarget = currentPath;
        if (item && item.isDir) {
          uploadTarget = item.path || currentPath;
        }
        triggerContextUpload(contextState.uploadUrl, uploadTarget);
        hideContextMenu();
        return;
      }

      if (!item) return;

      if (cmd === "open" && item.openUrl) {
        window.location.assign(item.openUrl);
        return;
      }

      if (cmd === "download" && item.downloadUrl) {
        window.location.assign(item.downloadUrl);
        return;
      }

      if (cmd === "copy-link" && item.directLink) {
        copyText(item.directLink, button);
        hideContextMenu();
        return;
      }

      if (cmd === "rename" && item.renameUrl) {
        var nextName = window.prompt("New name:", item.name);
        if (!nextName || nextName.trim() === "" || nextName.trim() === item.name) return;
        submitPost(item.renameUrl, {
          new_name: nextName.trim(),
          return_path: item.returnPath,
        });
        return;
      }

      if (cmd === "delete" && item.deleteUrl) {
        var label = item.isDir ? "Delete this folder and all files inside?" : "Delete this file?";
        if (!window.confirm(label)) return;
        submitPost(item.deleteUrl, {
          return_path: item.returnPath,
        });
      }
    });
  });

  contextColorButtons.forEach(function (swatch) {
    swatch.addEventListener("click", function () {
      if (!contextState.item || !contextState.item.isDir || !contextState.item.colorUrl) return;
      submitPost(contextState.item.colorUrl, {
        color: swatch.dataset.color || "",
        return_path: contextState.item.returnPath,
      });
    });
  });

  if (contextMenu) {
    contextMenu.addEventListener("click", function (event) {
      event.stopPropagation();
    });
  }

  document.addEventListener("click", function () {
    hideContextMenu();
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      hideContextMenu();
    }
  });

  window.addEventListener("resize", hideContextMenu);
  window.addEventListener("scroll", hideContextMenu, true);

  var finderGrid = query("#finder-grid");
  var moveStatus = query("#move-status");
  var dragSource = null;
  var moving = false;

  function removeDropHighlights() {
    queryAll(".drop-highlight").forEach(function (node) {
      node.classList.remove("drop-highlight");
    });
  }

  async function moveItem(sourcePath, targetDir, currentPath) {
    if (!sourcePath || moving) return;

    moving = true;
    setStatus(moveStatus, "Moving...", false);

    var payload = new URLSearchParams();
    payload.set("source", sourcePath);
    payload.set("target_dir", targetDir || "");
    payload.set("return_path", currentPath || "");

    try {
      var response = await fetch("/move", {
        method: "POST",
        headers: {
          "Content-Type": "application/x-www-form-urlencoded",
          "X-Requested-With": "XMLHttpRequest",
        },
        body: payload.toString(),
      });

      var data = {};
      try {
        data = await response.json();
      } catch (_error) {
        data = {};
      }

      if (!response.ok || !data.ok) {
        throw new Error(data.message || "Move failed.");
      }

      setStatus(moveStatus, data.message || "Move complete.", false);
      window.setTimeout(function () {
        window.location.assign(data.redirect_url || window.location.href);
      }, 260);
    } catch (error) {
      setStatus(moveStatus, error && error.message ? error.message : "Move failed.", true);
    } finally {
      moving = false;
    }
  }

  if (finderGrid) {
    var currentPath = finderGrid.dataset.currentPath || "";
    var mkdirUrl = finderGrid.dataset.mkdirUrl || "";
    var uploadUrl = finderGrid.dataset.uploadUrl || (uploadForm ? uploadForm.action : "");

    queryAll(".finder-item", finderGrid).forEach(function (item) {
      item.addEventListener("dragstart", function (event) {
        var relPath = item.dataset.relPath || "";
        if (!relPath) {
          event.preventDefault();
          return;
        }

        dragSource = {
          path: relPath,
          isDir: item.dataset.isDir === "1",
        };

        item.classList.add("dragging");
        if (event.dataTransfer) {
          event.dataTransfer.effectAllowed = "move";
          event.dataTransfer.setData("text/plain", relPath);
        }
      });

      item.addEventListener("dragend", function () {
        item.classList.remove("dragging");
        removeDropHighlights();
      });
    });

    finderGrid.addEventListener("contextmenu", function (event) {
      var interactive = event.target.closest("input,select,textarea");
      if (interactive) return;

      var targetItem = event.target.closest(".finder-item");
      event.preventDefault();
      event.stopPropagation();

      showContextMenu(event, {
        item: contextItemFromElement(targetItem),
        currentPath: currentPath,
        mkdirUrl: mkdirUrl,
        uploadUrl: uploadUrl,
      });
    });

    function bindDropTarget(targetNode, targetDir) {
      if (!targetNode) return;

      targetNode.addEventListener("dragover", function (event) {
        if (!dragSource) return;
        if (!targetDir && targetDir !== "") return;
        if (targetDir === dragSource.path) return;
        if (dragSource.isDir && targetDir.indexOf(dragSource.path + "/") === 0) return;

        event.preventDefault();
        if (event.dataTransfer) {
          event.dataTransfer.dropEffect = "move";
        }
        targetNode.classList.add("drop-highlight");
      });

      targetNode.addEventListener("dragleave", function (event) {
        if (event.relatedTarget && targetNode.contains(event.relatedTarget)) return;
        targetNode.classList.remove("drop-highlight");
      });

      targetNode.addEventListener("drop", function (event) {
        event.preventDefault();
        targetNode.classList.remove("drop-highlight");

        if (!dragSource) return;
        if (targetDir === dragSource.path) return;
        if (dragSource.isDir && targetDir.indexOf(dragSource.path + "/") === 0) {
          setStatus(moveStatus, "Cannot move folder into itself.", true);
          return;
        }

        moveItem(dragSource.path, targetDir, currentPath);
      });
    }

    queryAll(".drop-target", finderGrid).forEach(function (folderCard) {
      bindDropTarget(folderCard, folderCard.dataset.targetDir || "");
    });

    queryAll(".drop-dir").forEach(function (crumb) {
      bindDropTarget(crumb, crumb.dataset.targetDir || "");
    });
  }
})();
