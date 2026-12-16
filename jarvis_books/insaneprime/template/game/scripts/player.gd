# Placeholder player: a capsule you walk with WASD or an Xbox controller's left stick, turn with the arrow keys or
# the right stick and jump with Space or A. Replace the mesh with your own model.
extends CharacterBody3D

@export var speed := 5.0
@export var jump_velocity := 4.5
## Falling below this height puts the player back where the level started them.
@export var fall_limit := -20.0
## How fast the right stick turns the player and tilts the camera, in radians a second at full tilt.
@export var look_speed := 2.5

var gravity: float = ProjectSettings.get_setting("physics/3d/default_gravity", 9.8)
@onready var spawn: Vector3 = global_position


func _physics_process(delta: float) -> void:
	if global_position.y < fall_limit:
		var events = get_node_or_null("/root/EventLog")  # Jarvis's play-test recorder, when the game has it
		if events != null:
			events.event("death", {"cause": "fell"})
		global_position = spawn
		velocity = Vector3.ZERO
	if not is_on_floor():
		velocity.y -= gravity * delta
	elif Input.is_action_just_pressed("jump"):
		velocity.y = jump_velocity
	var look := Input.get_vector("look_left", "look_right", "look_up", "look_down")
	rotate_y(-look.x * look_speed * delta)
	var camera := get_node_or_null("Camera") as Camera3D
	if camera != null:
		camera.rotation.x = clampf(camera.rotation.x - look.y * look_speed * delta, -1.2, 0.4)
	var input := Input.get_vector("move_left", "move_right", "move_forward", "move_back")
	var direction := transform.basis * Vector3(input.x, 0.0, input.y)  # a light stick tilt walks slowly
	if direction != Vector3.ZERO:
		velocity.x = direction.x * speed
		velocity.z = direction.z * speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, speed)
		velocity.z = move_toward(velocity.z, 0.0, speed)
	move_and_slide()
