(function () {
  'use strict';

  function answerFor(question, options, freeText) {
    var answer = {
      question_id: String(question.id || ''),
      option_ids: options.map(function (option) { return String(option.id || ''); }),
      labels: options.map(function (option) { return String(option.label || ''); }),
      text: freeText,
    };
    if (options.length === 1 && options[0].scope) answer.scope = String(options[0].scope);
    return answer;
  }

  function collectAnswers(questions, blocks) {
    var answers = [];
    questions.forEach(function (question, index) {
      var block = blocks[index];
      var freeText = block.otherInput ? block.otherInput.value.trim() : '';
      if (freeText) {
        answers.push(answerFor(question, [], freeText));
        return;
      }
      if (block.selected.length) answers.push(answerFor(question, block.selected, ''));
    });
    return answers;
  }

  function lockCard(card) {
    card.classList.add('answered');
    Array.prototype.forEach.call(card.querySelectorAll('button'), function (button) {
      button.disabled = true;
    });
    Array.prototype.forEach.call(card.querySelectorAll('textarea'), function (input) {
      input.disabled = true;
    });
  }

  function submitAnswers(card, questions, blocks, hint, onSubmit) {
    if (card.classList.contains('answered')) return;
    var answers = collectAnswers(questions, blocks);
    if (answers.length !== questions.length) {
      hint.textContent = questions.length > 1
        ? 'Answer every question before submitting.'
        : 'Pick an option or write your own answer.';
      hint.hidden = false;
      return;
    }
    hint.hidden = true;
    lockCard(card);
    onSubmit({
      text: answers.map(function (answer) {
        return answer.text || answer.labels.join('\n');
      }).join('\n'),
      answers: answers,
    });
  }

  function markAnswered(card, blocks, answers) {
    (answers || []).forEach(function (answer) {
      var questionId = String(answer.question_id || '');
      var optionIds = (answer.option_ids || []).map(String);
      var labels = (answer.labels || []).map(String);
      var text = String(answer.text || '').trim();
      blocks.forEach(function (block) {
        if (block.questionId !== questionId) return;
        if (!optionIds.length && !labels.length && text && block.otherInput) {
          block.otherInput.value = text;
          block.otherInput.hidden = false;
          return;
        }
        block.optionButtons.forEach(function (entry) {
          if (optionIds.indexOf(entry.optionId) >= 0 || labels.indexOf(entry.label) >= 0) {
            entry.button.classList.add('selected');
          }
        });
      });
    });
    lockCard(card);
  }

  function renderQuestionCard(options) {
    var container = options.container;
    var questions = options.questions || [];
    var blocks = [];
    var card = document.createElement('div');
    card.className = 'question-card';

    var actions = document.createElement('div');
    actions.className = 'question-actions';
    var hint = document.createElement('div');
    hint.className = 'question-hint';
    hint.hidden = true;
    var submitButton = document.createElement('button');
    submitButton.className = 'question-submit-btn';
    submitButton.type = 'button';
    submitButton.textContent = 'Submit';
    var instantSubmit = questions.length === 1 && !questions[0].allow_multiple;
    submitButton.hidden = instantSubmit;

    function submit() {
      submitAnswers(card, questions, blocks, hint, options.onSubmit);
    }

    questions.forEach(function (question, questionIndex) {
      var block = document.createElement('div');
      block.className = 'question-block';
      var blockRecord = {
        questionId: String(question.id || ''),
        optionButtons: [],
        selected: [],
        otherInput: null,
      };
      blocks.push(blockRecord);
      if (question.prompt) {
        var prompt = document.createElement('div');
        prompt.className = 'question-prompt';
        prompt.textContent = question.prompt;
        block.appendChild(prompt);
      }

      var allowMultiple = !!question.allow_multiple;
      var optionsWrap = document.createElement('div');
      optionsWrap.className = 'question-options';
      (question.options || []).forEach(function (option) {
        var button = document.createElement('button');
        button.className = 'question-option-btn';
        button.type = 'button';
        button.textContent = option.label;
        var scopeLabels = {
          continuation: 'Continue current work',
          correction: 'Change current goal',
          new_goal: 'Start a new goal',
        };
        if (scopeLabels[option.scope]) {
          var scope = document.createElement('span');
          scope.className = 'question-option-scope';
          scope.textContent = scopeLabels[option.scope];
          button.appendChild(scope);
        }
        button.addEventListener('click', function () {
          if (card.classList.contains('answered')) return;
          hint.hidden = true;
          if (blockRecord.otherInput) {
            blockRecord.otherInput.value = '';
            blockRecord.otherInput.hidden = true;
          }
          var selectedIndex = blockRecord.selected.indexOf(option);
          if (selectedIndex >= 0) {
            blockRecord.selected.splice(selectedIndex, 1);
            button.classList.remove('selected');
            return;
          }
          if (!allowMultiple) {
            blockRecord.selected = [];
            Array.prototype.forEach.call(optionsWrap.querySelectorAll('button'), function (other) {
              other.classList.remove('selected');
            });
          }
          blockRecord.selected.push(option);
          button.classList.add('selected');
          if (instantSubmit) submit();
        });
        optionsWrap.appendChild(button);
        blockRecord.optionButtons.push({
          optionId: String(option.id || ''),
          label: String(option.label || ''),
          button: button,
        });
      });
      block.appendChild(optionsWrap);

      var otherInput = document.createElement('textarea');
      otherInput.className = 'question-other-input';
      otherInput.rows = 2;
      otherInput.placeholder = 'Your answer to this question\u2026';
      otherInput.hidden = true;
      otherInput.addEventListener('input', function () {
        hint.hidden = true;
        if (!otherInput.value.trim()) return;
        blockRecord.selected = [];
        blockRecord.optionButtons.forEach(function (entry) {
          entry.button.classList.remove('selected');
        });
      });
      otherInput.addEventListener('keydown', function (event) {
        if (event.key !== 'Enter' || event.shiftKey) return;
        event.preventDefault();
        submit();
      });
      blockRecord.otherInput = otherInput;

      var otherButton = document.createElement('button');
      otherButton.className = 'question-other-btn';
      otherButton.type = 'button';
      otherButton.textContent = 'Other\u2026';
      otherButton.addEventListener('click', function () {
        if (card.classList.contains('answered')) return;
        otherInput.hidden = false;
        submitButton.hidden = false;
        otherInput.focus();
      });
      block.appendChild(otherButton);
      block.appendChild(otherInput);
      card.appendChild(block);
    });

    submitButton.addEventListener('click', submit);
    actions.appendChild(submitButton);
    card.appendChild(hint);
    card.appendChild(actions);

    container.appendChild(card);
    // An array (even empty) means the question is settled and must not accept new input.
    if (Array.isArray(options.answers)) {
      markAnswered(card, blocks, options.answers);
    }
    options.onRendered();
    return card;
  }

  window.TARS_QUESTION_CARD = {
    renderQuestionCard: renderQuestionCard,
  };
})();
