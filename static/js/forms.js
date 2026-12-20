(function () {
  'use strict';

  var mobileMessages = {
    required: 'Mobile number is required.',
    length: 'Please enter a valid 10-digit mobile number.',
    invalid: 'Only 10 numeric digits are allowed.'
  };
  var trimNames = ['username', 'full_name', 'name', 'email', 'address', 'custName', 'custAddress'];

  function isMobileField(field) {
    return field.type === 'tel' || field.name === 'phone' || field.id === 'custPhone';
  }

  function fieldCaption(field) {
    var label = field.closest('label');
    if (!label) return '';
    var copy = label.cloneNode(true);
    copy.querySelectorAll('input,select,textarea,.required-mark,.field-error').forEach(function (node) {
      node.remove();
    });
    return copy.textContent.replace(/\s+/g, ' ').trim().replace(/\s*\*$/, '');
  }

  function setFieldError(field, message) {
    if (!field) return;
    var error = field.parentNode.querySelector(':scope > .field-error');
    if (!error) {
      error = document.createElement('span');
      error.className = 'field-error';
      error.id = field.id ? field.id + '-error' : 'field-error-' + Math.random().toString(36).slice(2);
      field.insertAdjacentElement('afterend', error);
    }
    error.textContent = message;
    field.classList.add('is-invalid');
    field.setAttribute('aria-invalid', 'true');
    var describedBy = (field.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean);
    if (describedBy.indexOf(error.id) === -1) describedBy.push(error.id);
    field.setAttribute('aria-describedby', describedBy.join(' '));
  }

  function clearFieldError(field) {
    if (!field) return;
    var error = field.parentNode.querySelector(':scope > .field-error');
    if (error) {
      field.setAttribute('aria-describedby', (field.getAttribute('aria-describedby') || '')
        .split(/\s+/).filter(function (id) { return id && id !== error.id; }).join(' '));
      error.remove();
    }
    field.classList.remove('is-invalid');
    field.removeAttribute('aria-invalid');
  }

  function requiredMessage(field) {
    var caption = fieldCaption(field);
    if (isMobileField(field)) return mobileMessages.required;
    return caption ? caption + ' is required.' : 'This field is required.';
  }

  function validateField(field) {
    if (!field || field.disabled || field.type === 'hidden' || field.type === 'checkbox' ||
        field.type === 'radio' || field.type === 'file') return '';

    if (trimNames.indexOf(field.name) !== -1 && field.type !== 'password') {
      field.value = field.value.trim();
    }

    var value = field.value;
    if (isMobileField(field)) {
      if (!value && !field.required) return '';
      if (!value) return mobileMessages.required;
      if (!/^[0-9]*$/.test(value) || value.length > 10) return mobileMessages.invalid;
      if (value.length !== 10) return mobileMessages.length;
    } else if (field.required && !value.trim()) {
      return requiredMessage(field);
    }

    if (field.type === 'email' && value && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value)) {
      return 'Please enter a valid email address.';
    }
    if (field.minLength > 0 && value && value.length < field.minLength) {
      if (field.name === 'password') return 'Use a password with at least ' + field.minLength + ' characters.';
      if (field.name === 'username') return 'Username must be at least ' + field.minLength + ' characters.';
      return 'Enter at least ' + field.minLength + ' characters.';
    }
    if (field.pattern && value && !(new RegExp('^(?:' + field.pattern + ')$')).test(value)) {
      if (field.name === 'username') return 'Use 3–32 letters, numbers, dots, underscores or hyphens.';
      return 'Please enter a valid value.';
    }
    if (field.name === 'confirm_password') {
      var password = field.form && field.form.elements.namedItem('password');
      if (password && value !== password.value) return 'The passwords do not match.';
    }
    return '';
  }

  function validateFields(container) {
    var fields = container.elements
      ? Array.prototype.slice.call(container.elements).filter(function (field) {
        return /^(INPUT|SELECT|TEXTAREA)$/.test(field.tagName);
      })
      : Array.prototype.slice.call(container.querySelectorAll('input,select,textarea'));
    var firstInvalid = null;
    fields.forEach(function (field) {
      var message = validateField(field);
      if (message) {
        setFieldError(field, message);
        if (!firstInvalid) firstInvalid = field;
      } else {
        clearFieldError(field);
      }
    });
    if (firstInvalid) {
      firstInvalid.focus();
      firstInvalid.scrollIntoView({ block: 'center', behavior: 'smooth' });
      return false;
    }
    return true;
  }

  function refreshRequiredMarks() {
    document.querySelectorAll('label').forEach(function (label) {
      var field = label.querySelector('input:not([type="hidden"]),select,textarea');
      var marker = label.querySelector(':scope > .required-mark');
      if (!field) return;   // labels using for="" (e.g. Scan Me) carry their own static asterisk
      if (field.required && !marker) {
        marker = document.createElement('span');
        marker.className = 'required-mark';
        marker.setAttribute('aria-hidden', 'true');
        marker.textContent = '*';
        label.insertBefore(marker, field);
      } else if (!field.required && marker) {
        marker.remove();
      }
    });
  }

  function fieldForMessage(message) {
    var text = message.toLowerCase();
    var names = [];
    if (/mobile|contact number|phone/.test(text)) names = ['phone', 'custPhone'];
    else if (/confirm|passwords do not match/.test(text)) names = ['confirm_password'];
    else if (/password/.test(text)) names = ['password'];
    else if (/username/.test(text)) names = ['username'];
    else if (/full name/.test(text)) names = ['full_name', 'custName', 'name'];
    else if (/delivery address|address/.test(text)) names = ['address', 'custAddress'];
    else if (/category/.test(text)) names = ['category_id', 'name'];
    else if (/price/.test(text)) names = ['price'];
    else if (/role/.test(text)) names = ['role'];
    else if (/payment method|payment/.test(text)) names = ['method', 'paymentMethod'];
    else if (/pickup or delivery/.test(text)) names = ['fulfillment'];
    else if (/name/.test(text)) names = ['name', 'full_name', 'custName'];

    for (var i = 0; i < names.length; i++) {
      var field = document.querySelector('[name="' + names[i] + '"],#' + names[i]);
      if (field && field.type !== 'hidden') return field;
    }
    return null;
  }

  document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('form[data-staff-role-form]').forEach(function (form) {
      var role = form.elements.namedItem('role');
      var phone = form.elements.namedItem('phone');
      if (!role || !phone) return;
      function updatePhoneRequirement() {
        phone.required = role.value === 'delivery';
      }
      role.addEventListener('change', updatePhoneRequirement);
      updatePhoneRequirement();
    });
    refreshRequiredMarks();
    document.querySelectorAll('input[type="tel"],input[name="phone"],#custPhone').forEach(function (field) {
      if (/^[0-9]{0,10}$/.test(field.value)) {
        field.dataset.lastValidMobile = field.value;
      } else {
        field.value = '';
        field.dataset.lastValidMobile = '';
        setFieldError(field, mobileMessages.invalid);
      }
    });
    document.querySelectorAll('form').forEach(function (form) {
      form.noValidate = true;
      if (form.hasAttribute('data-custom-validation')) return;   // e.g. Scan Me form (scanner.js)
      form.addEventListener('submit', function (event) {
        if (!validateFields(form)) event.preventDefault();
      });
    });

    document.querySelectorAll('.flash.error').forEach(function (flash) {
      var field = fieldForMessage(flash.textContent);
      if (field) {
        setFieldError(field, flash.textContent.trim());
        flash.hidden = true;
      }
    });
  });

  document.addEventListener('beforeinput', function (event) {
    var field = event.target;
    if (!isMobileField(field) || !event.inputType || event.inputType.indexOf('insert') !== 0 || !event.data) return;
    var start = field.selectionStart;
    var end = field.selectionEnd;
    var next = field.value.slice(0, start) + event.data + field.value.slice(end);
    if (!/^[0-9]*$/.test(event.data) || next.length > 10) {
      event.preventDefault();
      setFieldError(field, mobileMessages.invalid);
    }
  });

  document.addEventListener('paste', function (event) {
    var field = event.target;
    if (!isMobileField(field)) return;
    var text = (event.clipboardData || window.clipboardData).getData('text');
    var start = field.selectionStart;
    var end = field.selectionEnd;
    var next = field.value.slice(0, start) + text + field.value.slice(end);
    if (!/^[0-9]*$/.test(text) || next.length > 10) {
      event.preventDefault();
      setFieldError(field, mobileMessages.invalid);
    }
  });

  document.addEventListener('input', function (event) {
    var field = event.target;
    if (field.closest && field.closest('[data-custom-validation]')) return;
    if (isMobileField(field)) {
      if (!/^[0-9]*$/.test(field.value) || field.value.length > 10) {
        field.value = field.dataset.lastValidMobile || '';
        setFieldError(field, mobileMessages.invalid);
        return;
      }
      field.dataset.lastValidMobile = field.value;
    }
    if (field.classList.contains('is-invalid')) {
      var message = validateField(field);
      if (message) setFieldError(field, message);
      else clearFieldError(field);
    }
    if (field.name === 'password' && field.form) {
      var confirmation = field.form.elements.namedItem('confirm_password');
      if (confirmation && confirmation.classList.contains('is-invalid')) {
        var confirmMessage = validateField(confirmation);
        if (confirmMessage) setFieldError(confirmation, confirmMessage);
        else clearFieldError(confirmation);
      }
    }
  });

  document.addEventListener('change', function (event) {
    if (event.target.matches('select') && event.target.classList.contains('is-invalid')) {
      var message = validateField(event.target);
      if (message) setFieldError(event.target, message);
      else clearFieldError(event.target);
    }
    if (event.target.matches('select,input')) refreshRequiredMarks();
  });

  window.MishtiForms = {
    setFieldError: setFieldError,
    clearFieldError: clearFieldError,
    validate: validateFields,
    refreshRequiredMarks: refreshRequiredMarks
  };
}());