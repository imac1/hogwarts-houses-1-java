package com.hogwartshouses.service.DAO;

import com.hogwartshouses.model.Room;
import org.springframework.stereotype.Repository;

import java.util.ArrayList;
import java.util.List;
import java.util.Set;

@Repository
public class RoomMemory implements RoomDAO {

    

    private Set<Room> rooms;

    public RoomMemory(Set<Room> rooms) {
        this.rooms = rooms;
    }

    @Override
    public List<Room> getAllRooms() {
        return new ArrayList<>(rooms);
    }
}
